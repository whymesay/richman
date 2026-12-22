"""Deterministic screens produce conditional research leads. No target prices or orders."""
from datetime import UTC, datetime, timedelta
from hashlib import sha256
import re
from typing import Literal

from pydantic import BaseModel, Field

from .models import UtcDatetime
from .research_apple_cash import AppleCash, reconcile
from .research_claude import Packet
from .research_grid_outlook import Outlook, SPAN, available
from .research_grid_split import FRESH as REGION_FRESH, regional_signal
from .research_grid import GRID_SOURCE, LoadSignal, SUBJECT, grid_facts
from .research_public import FeedBatch, PublicFact
from .research_funding import Funding, SOFR, SUBJECT as FUNDING_SUBJECT, rows_for
from .research_public_packets import public_packet
from .research_radar_policy import statement_day
from .research_policy_split import PolicyFunding
from .research_real_rates import validate_real_rates
from .research_weekly import StudyLink
from .research_review import cash_conversion
from .research_radar_feeds import FEEDS, Headline, clean_url, read_document

ISSUERS = {"MU": "美光", "NVDA": "英伟达", "MSFT": "微软", "AAPL": "苹果"}
TOPICS = (*ISSUERS, "inflation", "curve", "realRates", "positions", "reserves", "flows", "etf")


class LinkedResearch(BaseModel):
    marketReport: str = Field(pattern=r"^[a-f0-9]{32}$")
    reserveReport: str = Field(pattern=r"^[a-f0-9]{32}$")


class Lead(BaseModel):
    weeklyReports: list[StudyLink] | None = Field(default=None, min_length=2, max_length=3, exclude_if=lambda v: v is None)
    linkedResearch: LinkedResearch | None = None
    policyFunding: PolicyFunding | None = None
    family: str
    topic: str
    category: Literal["grid", "earnings", "rates", "flows", "headline", "market"]
    level: Literal["watch", "priority"]
    direction: Literal["opportunity", "risk", "mixed"]
    title: str
    observation: str
    observedAt: UtcDatetime
    expiresAt: UtcDatetime
    chain: list[str]
    opportunity: str
    alternative: str
    invalidation: str
    horizon: str
    symbols: list[str]
    sourceName: str
    sourceUrl: str | None
    packet: Packet | None = None
    appleCash: AppleCash | None = None
    outlook: Outlook | None = None
    tailWindow: Funding | None = None

    def key(self) -> str:
        version = self.packet.key("signal") if self.packet else self.observation
        seed = [self.family, self.observedAt.isoformat(), self.level, self.title, version]
        if self.weeklyReports:
            seed.extend(x.topic + ":" + x.report for x in self.weeklyReports)
        if self.policyFunding:
            seed.append(self.policyFunding.model_dump_json())
        if self.linkedResearch:
            seed.extend([self.linkedResearch.marketReport, self.linkedResearch.reserveReport])
        if self.appleCash:
            seed.append(self.appleCash.model_dump_json())
        if self.tailWindow:
            seed.append(self.tailWindow.model_dump_json(exclude={"iorbCheckedAt"}))
        if self.outlook:
            seed.append(self.outlook.model_dump_json())
        return sha256("\n".join(seed).encode()).hexdigest()[:32]


def ahead(row: Outlook):
    low = row.direction == "low"
    start = row.endAt - SPAN
    return Lead(family=row.family(), topic="gridAhead", category="grid", level="watch", direction="mixed",
                title="PJM 日前预测偏" + ("低" if low else "高") + " · 待实测",
                observedAt=row.capturedAt, expiresAt=row.endAt, outlook=row,
                observation=(f"{start:%m-%d %H:%M} 至 {row.endAt:%m-%d %H:%M} UTC，预计用电 {row.forecastMWh:,.0f} MWh，"
                             f"较前 {row.weeks} 周同期预测中位数 {row.changePct:+.2f}%。尚未取得该时段实测。"),
                chain=["日前预测出现偏离", "核对同期实际用电与预测误差", "再查气温、区域负荷和云服务公告"],
                opportunity=("若实际用电也走低，先查气温和节假日，再比较云订单与单位算力成本。"
                             if low else "若实测和多期新增接入同向，再核对电力与散热设备的交付机会。"),
                alternative="日前预测可能已经反映天气或停工日程。区域用电不能单独识别 AI 需求。",
                invalidation="若预测被修订回门槛内，或实测未较同期显著同向偏离，撤销该时段的负荷假设。",
                horizon="预测时段结束、三小时实测到齐后复核",
                symbols=["MSFT", "NVDA"] if low else ["ETN", "VRT"],
                sourceName="EIA · PJM 日前预测", sourceUrl=GRID_SOURCE)


def screen_outlook(db, rows, now, leads, ends):
    # Only the first qualifying forecast per New York start date gets an alert.
    # A later publication may withdraw it, but cannot replace the frozen baseline.
    considered = set()
    for row in available(rows, now):
        family = row.family()
        existing = db.execute("SELECT payload,closed FROM radar_event WHERE family=? LIMIT 1", (family,)).fetchone()
        if existing:
            if not existing[1]:
                try:
                    old = Lead.model_validate_json(existing[0]).outlook
                except (ValueError, RecursionError):
                    continue
                if (old and old.endAt == row.endAt and row.capturedAt > old.capturedAt
                        and old.direction != row.direction):
                    ends[family] = "revised"
            continue
        if row.direction != "flat" and family not in considered:
            leads.append(ahead(row))
            considered.add(family)


def electricity(signal: LoadSignal) -> Lead | None:
    if signal.state not in ("watch", "persistent"):
        return None
    sustained = signal.state == "persistent"
    low = signal.direction == "low"
    w = next(item for item in signal.windows if item.hours == (6 if sustained else 3))
    label = "低于" if low else "高于"
    facts = grid_facts(signal)
    packet = Packet(focus="grid", subject=SUBJECT, facts=facts, purpose="radar", demo=False) if facts else None
    return Lead(family="grid", topic="grid", category="grid", level="priority" if sustained else "watch",
                direction="risk" if low else "opportunity",
                title=f"PJM 用电{label}日前预测 · {'持续偏离' if sustained else '早期偏离'}",
                observation=(f"{w.hours} 小时实际 {w.demandMWh:,.0f} MWh，较预测 {w.surprisePct:+.2f}%，"
                             f"前 {w.weeks} 周同期预测偏差中位数 {w.baselinePct:+.2f}%。"
                             f"同向偏离至少 2% 的有 {w.alignedHours} 个小时。"),
                observedAt=signal.through, expiresAt=signal.through + timedelta(hours=5),
                chain=(["区域负荷偏低", "核对云故障与机房运行", "若订单同步走弱，再查算力设备需求"]
                       if low else ["区域负荷偏高", "核对数据中心新增接入", "若扩容兑现，再查供电与散热订单"]),
                opportunity=("若云服务正常且负荷回落源于能效改善，比较单位算力成本下降能否改善云厂商毛利。"
                             "只有利用率、云订单和资本开支也走弱时，才上调算力需求降温的风险。"
                             if low else "若剔除天气后仍有持续增量，并有数据中心并网与采购合同佐证，跟踪供配电和散热设备的订单转化。"),
                alternative="区域总量无法区分机房与其他用户。先排查气温、假日、工业错峰、需求响应、故障和跨区迁移。",
                invalidation="若后续两个窗口回到正常偏差，或云利用率与订单不支持同向变化，撤销算力传导假设。",
                horizon="未来 3–24 小时复核负荷，下一季核对订单", symbols=["MSFT", "NVDA", "MU"] if low else ["ETN", "VRT"],
                sourceName="EIA-930 · PJM", sourceUrl=signal.sourceUrl, packet=packet)


def regional_lead(row):
    if not row or row.state not in ("low", "high"):
        return
    low = row.state == "low"
    return Lead(family="regional", topic="regional", category="grid", level="watch",
                direction="risk" if low else "opportunity",
                title="Dominion 分区用电相对其余 PJM " + ("偏低" if low else "偏高"),
                observation=(f"六小时分区用电较历史同期 {row.six.domPct:+.2f}%，其余 PJM {row.six.restPct:+.2f}%，"
                             f"相差 {row.six.spreadPp:+.2f} 个百分点。前后三小时分别相差 "
                             f"{row.first.spreadPp:+.2f}、{row.second.spreadPp:+.2f} 个百分点。"),
                observedAt=row.through, expiresAt=row.through + REGION_FRESH,
                chain=["局部用电与其余地区分化", "核查局地天气、供电事件与云服务状态", "对照订单与机房投运进度"],
                opportunity=("先查维护、停电和跨区调度。若云服务恢复后用电仍低，再核对订单、利用率与能效。"
                             if low else "若排除气温影响且多个时段持续偏高，再核对新增并网与配电设备交付。"),
                alternative="分区含住宅和工业负荷。两地的天气、节假日安排和行业构成不一致，不能单独识别算力使用率。",
                invalidation="下一独立六小时或次日同刻不再满足同向门槛时，重新评估局部变化是否持续。",
                horizon="六小时后与次日同刻复核", symbols=["MSFT", "NVDA"] if low else ["ETN", "VRT"],
                sourceName="EIA-930 · Dominion 与其余 PJM", sourceUrl=GRID_SOURCE)


def funding_lead(study: Funding):
    if study.state not in ("watch", "persistent"):
        return None
    point = study.points[-1]
    packet = Packet(focus="funding", subject=FUNDING_SUBJECT, purpose="radar", demo=False,
                    facts=[PublicFact(**row) for row in rows_for(study.points)])
    return Lead(**_evidence("funding", packet, point.day, 6, "纽约联储与联储理事会 · SOFR 与 IORB", SOFR, study.state == "persistent"),
                category="rates", direction="risk", title="隔夜担保融资相对准备金利率偏高",
                observation=(f"{point.day} SOFR {point.sofr:.2f}%，IORB {point.iorb:.2f}%，"
                             f"相差 {point.spreadBp:+.1f} bp。此前 20 次中位数 {study.baselineBp:+.1f} bp，"
                             f"近 5 次有 {study.elevatedDays} 次达到门槛。"),
                chain=["隔夜回购相对变贵", "核对结算与准备金变化", "评估短期融资敏感性"],
                opportunity="若压力持续，比较短期融资依赖较低、流动性缓冲较厚的机构。若价差回落，跟踪融资密集板块的修复。",
                alternative="抵押品供需、国债交割和季末资产负债表调整都可能影响回购利率。不能由此推断信用风险。",
                invalidation="若此后连续两个配对日回到门槛以内，或仅有期末变化，撤销持续融资压力假设。",
                horizon="未来 2–5 个有效观测日", symbols=["XLF", "KRE"])


def at_date(day):
    return datetime.combine(day, datetime.min.time(), UTC)


def _evidence(topic, packet, anchor, ttl, name, url, priority=True):
    return dict(family=topic, topic=topic, observedAt=at_date(anchor),
                expiresAt=at_date(anchor) + timedelta(days=ttl), sourceName=name, sourceUrl=url,
                level="priority" if priority else "watch", packet=packet.model_copy(update={"purpose": "radar"}))


def apple_quarter(batch, now):
    if (not batch or not batch.appleRollAt or batch.appleRollAt > now or batch.historicalImport
            or batch.historicalExtract or not batch.facts
            or any(f.source != "apple_ir" for f in batch.facts)):
        return None, None
    day = max(f.date for f in batch.facts)
    if not 0 <= (batch.appleRollAt.date() - day).days <= 85:
        return None, None
    if any(f.label == "经营现金流" and "单季" in f.basis and f.date == day for f in batch.facts):
        return batch.appleRollAt, None
    if (not batch.appleBase or batch.appleBaseImported or batch.appleBase.fetchedAt > batch.appleRollAt):
        return None, None
    bridge = reconcile(batch.facts, batch.appleBase.facts, batch.appleRollAt.date())
    return (batch.appleRollAt, bridge) if bridge else (None, None)


def earnings(ticker, packet, now, batch=None):
    # Never pair a YTD or a non-GAAP cash number with a standalone GAAP quarter.
    groups = {}
    for f in packet.facts:
        if "单季" in f.basis and "非 GAAP" not in f.basis:
            groups.setdefault((f.date, f.basis, f.url, f.filed, f.start), {})[f.label] = f.value
    if len(groups) < 2:
        return None
    recent, prior = sorted(groups, key=lambda g: g[0], reverse=True)[:2]
    if recent[1] != prior[1] or not 350 <= (recent[0] - prior[0]).days <= 380:
        return None
    rows = [groups[recent], groups[prior]]
    bridge = discovery = None
    if ticker == "AAPL":
        if not batch or batch.facts != packet.facts:
            return None
        discovery, bridge = apple_quarter(batch, now)
        if not discovery:
            return None
        if bridge:
            for row, cash in zip(rows, (bridge.current, bridge.comparator)):
                row["经营现金流"] = cash.operatingCash
    if any(not {"营业收入", "净利润", "净利率", "经营现金流"} <= row.keys() or row["营业收入"] <= 0 for row in rows):
        return None
    a, b = rows
    growth = (a["营业收入"] / b["营业收入"] - 1) * 100
    delta = a["净利率"] - b["净利率"]
    conversion = a["经营现金流"] / a["净利润"] if a["净利润"] > 0 else None
    reported = cash_conversion(packet, packet.facts[0].source)
    current_fcf = bridge.current.freeCash if bridge else reported.cash if reported else None
    prior_fcf = bridge.comparator.freeCash if bridge else reported.priorCash if reported else None
    cash_gap = (current_fcf is not None and prior_fcf is not None and a["净利润"] > b["净利润"]
                and (current_fcf < 0 or current_fcf < prior_fcf * .8))
    strong = growth >= 15 and delta >= 2 and conversion is not None and conversion >= 0.85 and not cash_gap
    divergence = cash_gap or (growth >= 10 and (delta <= -2 or (conversion is not None and conversion < 0.6)))
    pressure = delta <= -4 or growth <= -15
    # A high-growth release without margin or cash confirmation belongs in
    # the local watch list. Keep the paid threshold unchanged.
    watch = growth >= 15 and not (strong or divergence or pressure)
    if not (strong or divergence or pressure or watch):
        return None
    released = discovery.date() if discovery else recent[3]
    if not released or not recent[0] <= released <= now.date():
        return None
    name = ISSUERS[ticker]
    cash = f"经营现金流为净利润的 {conversion:.2f} 倍。" if conversion is not None else "净利润非正，现金转换倍数不适用。"
    if cash_gap:
        cash += (f"净利润增长，但扣除投资支出后现金由 {prior_fcf/1e8:,.2f} 亿变为 {current_fcf/1e8:,.2f} 亿美元。"
                 "需排查扩产、回款时点和资本支出口径。")
    evidence = _evidence(ticker, packet, released, 8, f"{name} · 季度公告", recent[2])
    if discovery:
        evidence.update(observedAt=discovery, expiresAt=discovery + timedelta(days=8), sourceName="苹果 · 本机首次发现换季")
        cash += "时间为本机首次发现换季，公告时刻未核实。"
    observation = f"截至 {recent[0]} 单季营收同比 {growth:+.1f}%，净利率同比 {delta:+.2f} 个百分点。{cash}"
    if watch:
        evidence["level"] = "watch"
        return Lead(**evidence, appleCash=bridge, category="earnings", direction="mixed",
                    title=name + "营收快速增长，等待盈利质量确认", observation=observation,
                    chain=["收入增长", "核对净利率与回款", "跟踪投资支出后的现金余量"],
                    opportunity="若下一季净利率同比改善、经营现金流覆盖净利润且投资后现金稳定，再研究增长兑现的空间。",
                    alternative="单季回款与交付时点可能错位，收入增长本身不能确认终端需求或估值空间。",
                    invalidation="若利润率转弱且回款不足，或投资后现金转负、同比下降超过两成，撤销增长兑现假设。",
                    horizon="下一份季报复核", symbols=[ticker])
    return Lead(**evidence, appleCash=bridge,
                category="earnings", direction="opportunity" if strong else "risk",
                title=name + ("收入和净利率同步走强" if strong else "增长与盈利质量背离" if divergence else "盈利承压"),
                observation=observation,
                chain=(["收入增长", "净利率改善且有现金支持", "复核新增订单与产能利用"]
                       if strong else ["净利润增长", "自由现金流承压", "核对产能投放与回款"]
                       if cash_gap else ["收入或利润率承压", "现金回收可能减速", "核对扩产与库存风险"]),
                opportunity=("若订单可见度和回款延续，可进一步研究利润改善向自由现金流转化的空间。"
                             "还需核对估值是否已经反映增长。" if strong else
                             "若去库存完成且现金流先于利润修复，跟踪经营杠杆恢复。确认前优先评估下行敞口。"),
                alternative="产品组合、价格周期、税项或收款时点均可能造成单季变化，无法仅凭总收入判断 AI 订单。",
                invalidation=("若下季净利率同比转降、存货快于收入增长或经营现金流持续落后，撤销改善假设。"
                              if strong else "若下季净利率同比回升且经营现金流覆盖净利润，降低风险等级。"),
                horizon="下一份季报前复核订单和回款", symbols=[ticker])


def rates(packet):
    move = next((f for f in packet.facts if f.label == "10 年期收益率变动" and f.start), None)
    if not move or abs(move.value) < 15 or (move.date - move.start).days > 12:
        return None
    high = move.value > 0
    return Lead(**_evidence("curve", packet, move.date, 5, "美国财政部 · 名义利率", move.url),
                category="rates", direction="risk" if high else "opportunity",
                title="长端利率快速" + ("上行" if high else "回落"),
                observation=f"{move.start} 至 {move.date} 的 5 个观测间隔，10 年期美债收益率变化 {move.value:+.0f} bp。",
                chain=["美债长端重定价", "核对实际利率与通胀补偿", "复查成长股估值敏感度"],
                opportunity=("若实际利率同步上行，比较现金流更早兑现、低再融资需求公司的相对韧性。"
                             if high else "若实际利率回落且盈利预期稳定，关注长久期成长企业的估值压力能否缓解。"),
                alternative="期限溢价、供给或避险需求也会改变名义利率。增长预期转差可能抵消折现率下降的影响。",
                invalidation="若实际利率反向变化或长端变动在随后五个交易日回吐过半，重新评估估值路径。",
                horizon="未来 5 个交易日", symbols=["QQQ", "MSFT", "NVDA"])


def offset_rates(packet):
    """Detect a real-rate shock hidden by opposite inflation compensation."""
    if not validate_real_rates(packet.facts):
        return None
    nominal, real, compensation = packet.facts[6:9]
    if (abs(nominal.value) >= 15 or abs(real.value) < 15 or abs(compensation.value) < 10
            or real.value * compensation.value >= 0 or (real.date - real.start).days > 12):
        return None
    up = real.value > 0
    return Lead(**_evidence("realRates", packet, real.date, 5, "美国财政部 · TIPS 与名义利率",
                           real.url, abs(real.value) >= 20),
                category="rates", direction="risk" if up else "opportunity",
                title="通胀补偿抵消了实际利率的" + ("上升" if up else "下降"),
                observation=(f"{real.start} 至 {real.date} 的 5 个配对间隔，十年期实际收益率变化 {real.value:+.1f} bp，"
                             f"通胀补偿代理变化 {compensation.value:+.1f} bp，名义收益率变化 {nominal.value:+.1f} bp。"),
                chain=["名义变动较小", "实际利率与通胀补偿反向", "核对长久期股权与硬资产的相对表现"],
                opportunity=("若实际利率抬升持续，关注回款更快、外部融资依赖更少的企业能否表现出相对韧性。" if up else
                             "若实际利率下降持续且利润预期稳定，关注现金流较远企业的估值压力缓解。同步核对原料涨价对毛利的影响。"),
                alternative="名义利率与 TIPS 的差值包含流动性与风险溢价，不能直接当作纯通胀预期。实际利率变化还可能反映增长预期变化。",
                invalidation="后续五个配对间隔内若实际收益率回吐至少一半原变动，或盈利预期转差，重新核对传导。",
                horizon="未来 5 个配对观测间隔", symbols=["QQQ", "TIP", "GLD"])


def position_driver(rows):
    # A positionTurn holds the latest pair first, then the preceding pair.
    if len(rows) == 14 and rows[0].source == rows[7].source and rows[0].date > rows[7].date:
        rows = rows[:7]
    changes = []
    for fact in rows:
        if not fact.label.endswith(" · 杠杆资金净持仓变化"):
            continue
        name = fact.label.split(" · ")[0]
        oi = next((r for r in rows if r.source == fact.source and r.label == name + " · 未平仓量"
                   and r.date == fact.date and r.value > 0), None)
        if oi:
            changes.append((abs(fact.value / oi.value), name, fact))
    return max(changes, key=lambda row: row[:2], default=None)


def capital(topic, packet):
    rows = packet.facts
    if topic == "reserves":
        values = [f for f in rows if f.label == "银行准备金变化" and f.start]
        week = next((f for f in values if (f.date - f.start).days == 7), None)
        month = next((f for f in values if (f.date - f.start).days == 28 and week and f.date == week.date), None)
        if not week or not month or abs(week.value) < 75_000:
            return None
        same = week.value * month.value > 0
        evidence = _evidence(topic, packet, week.date, 9, "美联储 · H.4.1", week.url, same)
        title = "银行准备金" + ("一周与四周同向变化" if same else "短期变化与四周趋势不同")
        observation = f"截至 {week.date}，一周变化 {week.value/100:+,.1f} 亿美元，四周变化 {month.value/100:+,.1f} 亿美元。"
        chain = ["准备金变化", "拆解财政账户与逆回购", "观察短期融资条件"]
        opportunity = "若隔夜融资压力回落，跟踪高融资需求板块的相对修复。若利差走阔，先评估对短期融资的依赖。"
        alternative = "税期或财政收支可使准备金短时波动。准备金变动无法证明资金进出股市。"
        invalidation = "若下周准备金反向且融资利差稳定，撤销资金压力持续的假设。"
        symbols, horizon = ["XLF", "KRE"], "下一期周报"
    elif topic == "positions":
        driver = position_driver(rows)
        if not driver or driver[0] < .025:
            return None
        ratio, name, move = driver
        evidence = _evidence(topic, packet, move.date, 11, "CFTC · TFF 仅期货", move.url, ratio >= .04)
        title = f"{name} 杠杆资金净仓明显变化"
        observation = (f"截至 {move.date}，较上期净仓变化 {move.value:+,.0f} 张，"
                       f"变动绝对值为本期未平仓量的 {ratio:.2%}。")
        chain = ["期货净仓调整", "区分对冲与主动方向", "核对现货及资金确认"]
        opportunity = "若现货趋势与后续净仓变化同向，跟踪趋势延续。若价格反向，关注拥挤仓位回补的可能。"
        alternative = "跨市场套利、套保和移仓换月都可能改变净持仓，净仓变化无法折算成资金流。"
        invalidation = "若下一报告期净仓变化反向或现货持续不确认，撤销方向假设。"
        symbols, horizon = {"标普 500 E-mini": ["SPY"], "美国 10 年期国债": ["IEF"], "比特币": ["BTC"]}.get(name, []), "下一期持仓报告"
    elif topic == "flows":
        net = next((f for f in rows if f.label == "美国长期证券合计 · 境外净买入"), None)
        prior = next((f for f in rows if f.label == "美国长期证券合计 · 近三月境外净买入"), None)
        if not net or not prior or net.date != prior.date or abs(net.value) < 25_000 or net.value * prior.value >= 0:
            return None
        evidence = _evidence(topic, packet, net.date, 90, "美国财政部 · TIC", net.url, abs(net.value) >= 75_000)
        title = "境外资金单月方向与近三月合计相反"
        observation = (f"{net.date:%Y-%m} 美国长期证券境外净买入 {net.value/100:+,.1f} 亿美元，"
                       f"含当月的三月合计 {prior.value/100:+,.1f} 亿美元。")
        chain = ["跨境交易反向", "拆分股票与国债", "核对美元与利率变化"]
        opportunity = "若境外需求持续向国债倾斜，可进一步核对长端融资成本是否缓解。若流向股票，核查行业广度。"
        alternative = "数据披露滞后，估值变化和持仓余额不能代表当月交易。单月反向可能来自再平衡。"
        invalidation = "下一期若重回三月主方向，或分项不支持，撤销结构转向假设。"
        symbols, horizon = ["SPY", "IEF"], "下一期 TIC 月报"
    else:
        values = sorted((f for f in rows if f.label == "ETF 份额净发行"), key=lambda f: f.date, reverse=True)
        if len(values) < 2 or abs(values[0].value - values[1].value) < 250 or not values[0].filed:
            return None
        latest, prior = values[:2]
        evidence = _evidence(topic, packet, latest.filed, 15, "美联储 · 金融账户", latest.url, False)
        title = "ETF 份额净发行节奏变化"
        observation = (f"截至 {latest.date} 的季度，季调年率为 {latest.value:,.1f} 十亿美元，"
                       f"较上季变化 {latest.value-prior.value:+,.1f} 十亿美元。")
        chain = ["ETF 净发行", "分辨债券与股票配置", "核查市场广度"]
        opportunity = "若份额净发行加速且公司股票净取得同步增强，可核对宽基配置需求的持续性。"
        alternative = "季调年率不能当作实际季度流量，也不能归因于单只 ETF。"
        invalidation = "若下一季发行节奏反转或分项与总量相反，放弃配置延续假设。"
        symbols, horizon = ["SPY", "BND"], "下一次金融账户发布"
    return Lead(**evidence, category="flows", direction="mixed", title=title, observation=observation, chain=chain,
                opportunity=opportunity, alternative=alternative, invalidation=invalidation,
                horizon=horizon, symbols=symbols)


_RESOLVED = re.compile(r"\b(resolved|restored|recovered|mitigated|postmortem|post.incident|completed)\b", re.I)


def resolved(title):
    if re.search(r"\b(?:not(?: yet)?|partially|partly|almost|mostly|not fully)\s+(?:resolved|restored|recovered|mitigated|completed)\b", title, re.I):
        return False
    return bool(_RESOLVED.search(title))


def news(source: str, item: Headline, now) -> Lead | None:
    if item.at > now or clean_url(source, item.url) != item.url:
        return None
    title = item.title.lower()
    statement = source == "fed" and statement_day(item, now)
    cloud = source in ("azure", "cloud")
    if cloud:
        if resolved(title) or not re.search(r"outage|disruption|issues?|impact|degrad|latency|errors?|unavailab", title):
            return None
        headline = "云服务状态更新，待核对影响范围"
        chain = ["服务异常", "核对区域与受影响产品", "判断是短时中断还是需求转移"]
        idea = "若同一地区多次发生可用性问题，可研究冗余部署和跨云迁移需求，先核对受影响服务的份额。"
        other = "软件配置、网络故障也会导致报错。未核实区域、时段和业务前，不能解释 PJM 用电变化。"
        check = "恢复公告、区域不重合或不涉及计算产品时，取消负荷关联假设。"
        symbols = ["MSFT"] if source == "azure" else ["GOOGL"]
    elif source == "eia" and re.search(r"power|electric|nuclear|data cent|grid|pjm|capacity", title):
        headline = "能源供需出现新披露"
        chain = ["电力或容量披露", "复核地区、投产时间与约束", "跟踪电力设备招标"]
        idea = "若机组扩容有许可、预算和交付计划支持，研究变压器、配电和工程供应商的订单能见度。"
        other = "规划容量可能延期或用于替换退役资产，不能当作已经增加的可用供给。"
        check = "若项目不涉及新增并网，或没有签约与资金安排，撤销新增设备需求假设。"
        symbols = ["ETN", "PWR"]
    elif statement:
        headline = "美联储发布议息声明，等待利率反应"
        chain = ["议息声明发布", "核对两年期与十年期实际收益率", "复核后续五期短端变化"]
        idea = "若短端和长端实际收益率同步回落，再核对利率敏感标的的盈利预期是否稳定。"
        other = "日频利率变化还可能来自当日经济数据、国债供给和仓位调整。不能把变化全部归因于声明。"
        check = "若五期后两年期收益率累计变化只保留声明日变化的一半或更少，撤销同向延续假设。"
        symbols = ["IEF", "QQQ"]
    elif source == "fed" and re.search(r"fomc|monetary policy|interest rate|economic projections|minutes of the federal open market committee", title):
        headline = "美联储发布政策相关文件"
        chain = ["政策文件发布", "核对决定及措辞变化", "比较短端与实际利率"]
        idea = "先确认是否有超预期变化，再观察利率敏感资产的折现压力是否改善。"
        other = "声明、纪要和预测的时点不同，仅凭标题无法判断政策方向。"
        check = "若无新增政策信息或利率曲线没有确认，撤销重定价假设。"
        symbols = ["IEF", "QQQ"]
    elif source == "nvda" and re.search(r"results|earnings|infrastructure|data cent|gigawatt|manufactur|capacity|supply", title):
        headline = "英伟达发布业绩或基础设施消息"
        chain = ["发行人公告", "区分订单、框架协议与意向", "核对交付、收入和现金流"]
        idea = "若有约束性采购且交付排期明确，跟踪加速器、存储与供电配套的收入确认。"
        other = "营销合作和远期规划可能没有采购承诺，公告金额也可能重复计算。"
        check = "若未披露订单与交付或后续财报没有印证，撤销需求上修假设。"
        symbols = ["NVDA", "MU"]
    else:
        return None
    deadline = item.at + timedelta(hours=12 if cloud else 72)
    if now >= deadline:
        return None
    return Lead(family=story_family(source, item), topic="fedStatement" if statement else source,
                category="headline", level="watch",
                direction="mixed", title=headline, observation=item.title, observedAt=item.at, expiresAt=deadline,
                chain=chain, opportunity=idea, alternative=other, invalidation=check, horizon="未来五个配对观测间隔" if statement else "未来 12 小时" if cloud else "未来 3 天核对原文",
                symbols=symbols, sourceName=FEEDS[source]["name"] + (" · 仅更新时间" if item.updatedOnly else " · 发布"),
                sourceUrl=item.url)


def story_family(key, item):
    return key + "/" + sha256(item.url.encode()).hexdigest()[:16]


def screen(store, db, now, *, aihot_enabled=False):
    from .research_grid_demand import watch
    from .research_rotation import packet_for, signal as rotation
    from .research_radar_investment import investment
    from .research_public_packets import TOPICS as feeds
    companies = {}
    batch = FeedBatch(store, db, now)
    leads, ends = [], {}
    for topic in TOPICS:
        state, packet = public_packet(store, topic, now, batch)
        if topic == "inflation":
            from .research_macro_turn import first_print
            view = batch.get(store, "fred", now)[1]
            early = first_print(view, now)
            if early and early.observedAt <= now < early.expiresAt:
                leads.append(early)
            elif state == "ok" and packet:
                ends["macroFirst"] = "superseded"
        if not packet or state != "ok":
            continue
        if topic in ISSUERS:
            issuer = batch.get(store, feeds[topic][0], now)[1].batch
            if issuer and not issuer.historicalImport and not issuer.historicalExtract:
                companies[topic] = packet
            lead = earnings(topic, packet, now, issuer if topic == "AAPL" else None)
        elif topic == "inflation":
            from .research_macro_turn import signal as macro_turn
            view = batch.get(store, "fred", now)[1]
            lead = macro_turn(view, packet, now)
        elif topic == "curve":
            lead = rates(packet)
        elif topic == "realRates":
            lead = offset_rates(packet)
        else:
            lead = capital(topic, packet)
            if not lead and topic == "positions":
                from .research_position_turn import detect
                lead = detect(db, batch, now)
        if lead and lead.observedAt <= now < lead.expiresAt:
            leads.append(lead)
        elif not lead:
            ends[topic] = "threshold"
    from .research_tic_divergence import screen as screen_tic
    screen_tic(db, batch, now, leads, ends)
    joint = packet_for(batch, now)
    if rotated := rotation(joint, now):
        leads.append(rotated)
    elif joint and joint.facts[0].filed:
        ends["capitalRotation"] = "threshold"
    if combined := investment(companies, now):
        leads.append(combined)
    funding = read_document(db, "funding", now)
    if funding and funding.funding and funding.funding.points[-1].day < now.date():
        from .research_sofr_tail import early as tail_watch
        if tail := tail_watch(funding.funding):
            leads.append(tail)
        elif funding.funding.state != "stale" and all(p.band for p in funding.funding.points):
            ends["sofrTail"] = "normal"
        if lead := funding_lead(funding.funding):
            leads.append(lead)
        elif funding.funding.state == "normal":
            previous = funding.funding.points[-2].spreadBp
            cutoff = max(10, 5 + funding.funding.baselineBp)
            if previous < cutoff:
                ends["funding"] = "normal"
    grid = read_document(db, "grid", now)
    if grid and grid.grid and grid.grid.through <= now:
        screen_outlook(db, grid.outlook, now, leads, ends)
        if early := watch(db, grid.grid, now):
            leads.append(early)
        if lead := electricity(grid.grid):
            leads.append(lead)
        elif grid.grid.state == "normal" and grid.gridRecovered:
            ends["grid"] = "normal"
    indices = read_document(db, "chips", now)
    if indices and indices.tape:
        from .research_chip_signal import signal as divergence_signal
        from .research_chip_market import last_session
        if lead := divergence_signal(indices.tape, now):
            leads.append(lead)
        elif indices.tape.rows[-1].day == last_session(now):
            ends["chipDivergence"] = "threshold"
    local = regional_signal(db, now)
    if lead := regional_lead(local):
        leads.append(lead)
    elif local and local.state == "flat":
        ends["regional"] = "normal"
    if not aihot_enabled:
        return leads, ends, batch
    covered = {lead.sourceUrl.rstrip("/") for lead in leads if lead.topic == "NVDA" and lead.sourceUrl}
    for key in FEEDS:
        doc = read_document(db, key, now)
        if doc:
            if key in ("nvda", "fed"):
                from .research_release_checks import classify, early_leads
                leads.extend(early_leads(key, doc, now, covered))
            for item in doc.headlines:
                if (key in ("nvda", "fed") and classify(key, item)
                        and not (key == "fed" and statement_day(item, now))):
                    continue
                if key == "nvda" and item.url.rstrip("/") in covered:
                    ends[story_family(key, item)] = "superseded"
                    continue
                if lead := news(key, item, now):
                    if key == "eia":
                        from .research_uprates import upgrade
                        lead = upgrade(db, lead, item, now)
                    leads.append(lead)
                elif (key in ("azure", "cloud") and item.at <= now and resolved(item.title)
                      and clean_url(key, item.url) == item.url):
                    ends[story_family(key, item)] = "resolved"
    return leads, ends, batch
