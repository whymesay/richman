"""Predefined, dated follow-ups. Preserve the first result, including ambiguous outcomes."""
from datetime import datetime, timedelta
from statistics import median
from typing import Literal

from pydantic import BaseModel, Field

from .models import UtcDatetime
from .research_capex import SYMBOLS as CYCLE_SYMBOLS, assemble, quarter
from .research_cftc import adjacent_reports
from .research_claude import Packet
from .research_strength import StrengthResult, check as check_strength
from .research_review import cash_conversion
from .research_funding import SOFR
from .research_grid_demand import DemandWindow
from .research_grid_outlook import block, pct
from .research_grid import HOUR, GRID_SOURCE, load_signal
from .research_grid_split import divergence
from .research_real_rates import paired_history, validate_real_rates
from .research_grid_replay import PairedLoad, read_hours, regional_check
from .research_public import tips_url
from .research_radar_context import links
from .research_radar_power import capture as capture_power, follow as follow_power
from .research_radar_positions import capture as capture_position, comparison_text
from .research_radar_policy import assessment, read_pulse, statement_day
from .research_radar_weather import compare as compare_weather
from .research_radar_feeds import Headline, read_document
from .research_radar_signals import ISSUERS, Lead, apple_quarter, at_date, position_driver


class ReportPair(BaseModel):
    original: str = Field(pattern="^[a-f0-9]{32}$")
    review: str = Field(pattern="^[a-f0-9]{32}$")


class FollowUp(BaseModel):
    netPurchases: int | None = None
    strength: StrengthResult | None = None
    reportPair: ReportPair | None = None
    kind: str
    through: UtcDatetime
    recordedAt: UtcDatetime
    title: str
    text: str
    outcome: Literal["support", "challenge", "mixed"]
    source: str
    sourceUrl: str | None
    relatedEventId: str | None = None
    pairedLoad: PairedLoad | None = None
    demandWindows: tuple[DemandWindow, DemandWindow] | None = None


def reserve_check(lead, weeks, now):
    if not lead.packet or not weeks:
        return
    day = lead.observedAt.date()
    facts = lead.packet.facts
    weekly = next((f for f in facts if f.label == "银行准备金变化" and f.start == day - timedelta(days=7)), None)
    start = next((f for f in facts if f.label == "银行准备金" and f.date == day), None)
    treasury = next((f for f in facts if f.label == "财政部一般账户" and f.date == day), None)
    if not weekly or not start or not treasury or not weekly.value:
        return
    rows = {w.asOf: w for w in weeks if w.asOf <= now.date()}
    subsequent = [rows.get(day + timedelta(weeks=i)) for i in (1, 2)]
    sign = 1 if weekly.value > 0 else -1
    for i, row in enumerate(subsequent, 1):
        if not row or not subsequent[0]:
            return
        delta = row.reserves - start.value
        treasury_change = row.treasury - treasury.value
        reversed_balance = sign * delta <= -abs(weekly.value)
        same_direction = sign * delta > 0
        title = "准备金延续原方向" if same_direction else "准备金回到变化前水平" if reversed_balance else "准备金方向未延续"
        text = (f"第 {i} 周准备金较预警基准变化 {delta/100:+,.1f} 亿美元，"
                f"财政部一般账户变化 {treasury_change/100:+,.1f} 亿美元。")
        if i == 2:
            two = sign * (subsequent[0].treasury - treasury.value) > 0 and sign * (row.treasury - subsequent[0].treasury) > 0
            trend = "增加" if sign > 0 else "回落"
            text += f"财政部账户连续两周{trend}。" if two else f"财政部账户未连续两周{trend}。"
        yield FollowUp(kind=f"reserve{i}", through=at_date(row.asOf), recordedAt=now, title=title, text=text,
                       outcome="support" if same_direction else "challenge" if reversed_balance else "mixed",
                       source="美联储 H.4.1", sourceUrl=weekly.url)


def outlook_check(row, grid, now):
    if not row or now < row.endAt:
        return
    hours = block(row.endAt)
    if any("D" not in grid.get(t, {}) for t in hours):
        return
    actual = sum(grid[t]["D"] for t in hours)
    change = pct(actual, row.usualDemandMWh)
    error = pct(actual, row.forecastMWh)
    same = (-1 if row.direction == "low" else 1) * change
    sustained = same >= row.thresholdPct
    title = "实测同向达到门槛" if sustained else "实测未确认日前异常"
    yield FollowUp(kind="gridAhead", through=row.endAt, recordedAt=now, title=title,
                   text=(f"该三小时实测 {actual:,.0f} MWh，比当时的日前预测 {error:+.2f}%，"
                         f"相对历史同期实测中位数 {row.usualDemandMWh:,.0f} MWh 变化 {change:+.2f}%。"
                         f"本次沿用原方向及 {row.thresholdPct:.2f}% 总量门槛，只核对负荷。"),
                   outcome="support" if sustained else "challenge", source="EIA · PJM 实测", sourceUrl=GRID_SOURCE)


def region_check(lead, grid, dom, now):
    end = lead.observedAt
    if end > now:
        return
    low = lead.family.endswith("/low") if lead.topic == "gridDemand" else lead.direction == "risk"
    n = 6 if lead.level == "priority" or lead.topic == "gridDemand" else 3
    area = regional_check(grid, dom, end, "low" if low else "high", n)
    if area:
        title = {"concentrated": "分区偏离更突出", "broad": "其他地区也有同向变化",
                 "opposite": "分区与预警反向", "unclear": "分区差异不明显"}[area.state]
        outcome = {"concentrated": "support", "opposite": "challenge"}.get(area.state, "mixed")
        yield FollowUp(kind="region", through=end, pairedLoad=area.paired, recordedAt=now, title=title, outcome=outcome,
                       text=(f"较此前 {area.weeks} 周同一时段中位数，Dominion 变化 {area.domPct:+.2f}%，"
                             f"其余 PJM 地区变化 {area.restPct:+.2f}%。分区也包含住宅及工业用电，不能据此归因算力。"),
                       source="EIA-930 · 分区", sourceUrl=GRID_SOURCE)


def grid_check(lead, grid, dom, now):
    yield from region_check(lead, grid, dom, now)
    end = lead.observedAt
    sign = "low" if lead.direction == "risk" else "high"
    for h in (6, 24):
        time = end + HOUR * h
        if time > now or "D" not in grid.get(time, {}):
            continue
        later = load_signal(grid, time)
        if later.state in ("incomplete", "stale"):
            continue
        same = later.direction == sign
        yield FollowUp(kind=f"grid{h}", through=time, recordedAt=now,
                       title=f"{h} 小时后" + ("仍同向偏离" if same else "已回到阈值内" if later.direction == "flat" else "出现反向偏离"),
                       text=f"滚动 3 小时电量较日前预测 {later.windows[0].surprisePct:+.2f}%。仅核对信号持续性。",
                       outcome="support" if same else "challenge", source="EIA-930 · PJM", sourceUrl=GRID_SOURCE)


def regional_followup(lead, grid, dom, now):
    for hours in (6, 24):
        target = lead.observedAt + hours * HOUR
        # Evaluate at the target, not the date the delayed regional report arrived.
        if target > now:
            continue
        row = divergence(grid, dom, target, target)
        if not row:
            continue
        same = row.state == ("low" if lead.direction == "risk" else "high")
        yield FollowUp(kind=f"regional{hours}", through=target, recordedAt=now,
                       title=f"{hours} 小时后" + ("局部分化延续" if same else "未确认同向分化"),
                       outcome="support" if same else "challenge",
                       text=(f"六小时分区用电较同期 {row.six.domPct:+.2f}%，其余地区 {row.six.restPct:+.2f}%。"
                             "只比较分化是否持续，不对设施或算力归因。"),
                       source="EIA-930 · Dominion 与其余 PJM", sourceUrl=GRID_SOURCE)


def funding_check(lead, study, now):
    if not study or not lead.packet or study.state == "stale":
        return
    day = lead.observedAt.date()
    cutoff = max(10, 5 + (lead.packet.facts[-1].value if lead.topic == "funding" else study.baselineBp))
    points = [p for p in study.points if day < p.day < now.date()]
    if len(points) < 2 or not any(p.day == day for p in study.points) or (points[1].day - day).days > 7:
        return
    first, second = points[:2]
    if lead.topic == "reserves":
        # Do not use a later window that already contains either verification day.
        before = [p.spreadBp for p in study.points if p.day <= day]
        if len(before) < 20:
            return
        cutoff = max(10, median(before[-20:]) + 5)
    elevated = sum(p.spreadBp >= cutoff for p in (first, second))
    direction = "support" if elevated == 2 else "challenge" if elevated == 0 else "mixed"
    if lead.topic == "reserves":
        move = next((f for f in lead.packet.facts if f.label == "银行准备金变化"
                     and f.start == day - timedelta(days=7)), None)
        if not move or move.value >= 0:
            direction = "mixed"
    yield FollowUp(kind="funding", through=at_date(second.day), recordedAt=now,
                   title=("融资利差持续偏高" if elevated == 2 else "融资利差未持续偏高"),
                   text=(f"基准日后两个配对日 SOFR 与 IORB 的利差为 {first.spreadBp:+.1f} 和 {second.spreadBp:+.1f} bp，"
                         f"核对门槛为 {cutoff:.1f} bp。只检验隔夜融资压力。"),
                   outcome=direction, source="纽约联储与联储理事会 · SOFR / IORB", sourceUrl=SOFR)


def curve_check(lead, history, now):
    if not lead.packet or not history:
        return
    day = lead.observedAt.date()
    move = next((f for f in lead.packet.facts if f.label == "10 年期收益率变动"), None)
    anchor = next((f for f in lead.packet.facts if f.label == "美国10 年期国债收益率"), None)
    later = sorted((r for r in history if day < r.sessionDate <= now.date()), key=lambda r: r.sessionDate)
    if not move or not move.value or not anchor or len(later) < 5 or (later[4].sessionDate - day).days > 11:
        return
    if not any(r.sessionDate == day for r in history):
        return
    extra = (later[4].tenYearPct - anchor.value) * 100
    retained = (move.value + extra) / move.value
    outcome = "support" if retained >= 1 else "challenge" if retained <= .5 else "mixed"
    yield FollowUp(kind="curve", through=at_date(later[4].sessionDate), recordedAt=now,
                   title="长端利率五期后复核", outcome=outcome,
                   text=f"原五期变动 {move.value:+.1f} bp，随后五个观测间隔变化 {extra:+.1f} bp。未评估股价变化。",
                   source="美国财政部 · 名义利率", sourceUrl=move.url)


def rate_check(lead, nominal, real, now):
    if (not lead.packet or not nominal or not real or
            lead.topic == "realRates" and not validate_real_rates(lead.packet.facts)):
        return
    anchor = lead.observedAt.date()
    pairs = [p for p in paired_history(nominal, real) if p.sessionDate <= now.date()]
    index = next((i for i, p in enumerate(pairs) if p.sessionDate == anchor), None)
    if index is None:
        return
    end = pairs[index]
    if lead.topic == "curve":
        move = next((f for f in lead.packet.facts if f.label == "10 年期收益率变动" and f.start), None)
        if not move or not move.value or index < 5 or pairs[index-5].sessionDate != move.start:
            return
        base = pairs[index-5]
        if (not all(p.connected for p in pairs[index-4:index+1])
                or abs((end.nominalPct-base.nominalPct)*100 - move.value) > 0.001):
            return
        real_move = round((end.realPct - base.realPct)*100, 4)
        direction = real_move / move.value
        outcome = "support" if direction >= .5 else "challenge" if direction < 0 else "mixed"
        yield FollowUp(kind="decomposition", through=at_date(anchor), recordedAt=now,
            title="名义利率变化的来源", outcome=outcome,
            text=(f"原窗口实际收益率变化 {real_move:+.1f} bp，通胀补偿代理变化 {move.value-real_move:+.1f} bp。"
                  "仅核对实际利率是否同向贡献至少一半。通胀补偿还包含风险与流动性溢价。"),
            source="美国财政部 · TIPS", sourceUrl=tips_url(anchor.year))
        return
    if index + 5 >= len(pairs) or not all(p.connected for p in pairs[index+1:index+6]):
        return
    start = lead.packet.facts[1]
    change = lead.packet.facts[7].value
    later = pairs[index+5]
    if (not change or start.date != anchor or end.realPct != start.value
            or (later.sessionDate - anchor).days > 12):
        return
    additional = round((later.realPct - start.value)*100, 4)
    retained = (change + additional) / change
    yield FollowUp(kind="real5", through=at_date(later.sessionDate), recordedAt=now,
                   title="实际收益率五期后复核",
                   outcome="support" if retained >= 1 else "challenge" if retained <= .5 else "mixed",
                   text=(f"原窗口实际收益率变化 {change:+.1f} bp，随后五个配对间隔变化 {additional:+.1f} bp。"
                         "只验证折现因素的持续性。"), source="美国财政部 · TIPS", sourceUrl=tips_url(later.sessionDate.year))


def position_sides(lead, series, move, now):
    """Attach arithmetic context only if the cached pair still matches the frozen alert."""
    if not move.start or move.date > now.date() or not adjacent_reports(move.start, move.date):
        return
    rows = {p.date: p for p in series.observations}
    start, end = rows.get(move.start), rows.get(move.date)
    if not start or not end or not start.sides or not end.sides:
        return
    original = {f.label: f.value for f in lead.packet.facts if f.date == move.date and f.source == move.source}
    name = series.name + " · "
    if (original.get(name + "未平仓量") != end.openInterest
            or original.get(name + "杠杆资金净持仓") != end.leveraged
            or end.leveraged - start.leveraged != move.value
            or original.get(name + "资管机构净持仓") != end.managers
            or original.get(name + "资管机构净持仓变化") != end.managers - start.managers):
        return
    parts = []
    for field, group in (("leveraged", "杠杆资金"), ("managers", "资管机构")):
        long = getattr(end.sides, field + "Long") - getattr(start.sides, field + "Long")
        short = getattr(end.sides, field + "Short") - getattr(start.sides, field + "Short")
        parts.append(f"{group}多头 {long:+,} 张、空头 {short:+,} 张，净仓 {long-short:+,} 张。")
    yield FollowUp(kind="positionSides", through=at_date(move.date), recordedAt=now,
                   title=series.name + " · 多空变动拆解", outcome="mixed",
                   text=f"{move.start} 至 {move.date}，" + "".join(parts) + "同一期持仓拆解，不能确认资金流向或趋势延续。",
                   source=lead.sourceName, sourceUrl=move.url)


def capital_check(lead, batch, now):
    if not lead.packet or not batch:
        return
    facts = lead.packet.facts
    if lead.topic == "positions":
        driver = position_driver(facts)
        if not driver:
            return
        _, _, first = driver
        series = next((r for r in batch.positions or [] if "cftc:" + r.contractCode == first.source), None)
        if not series:
            return
        yield from position_sides(lead, series, first, now)
        later = min((p for p in series.observations if first.date < p.date <= now.date()),
                    key=lambda p: p.date, default=None)
        original = next((f for f in facts if f.source == first.source and f.label.endswith(" · 杠杆资金净持仓")), None)
        if not later or not original or not adjacent_reports(first.date, later.date):
            return
        change = later.leveraged - original.value
        label = first.label.split(" · ")[0]
        title, text = "下期杠杆资金净仓", comparison_text(label, first.value, change)
        period = later.date
    elif lead.topic == "flows":
        first = next((f for f in facts if f.label == "美国长期证券合计 · 境外净买入"), None)
        if not first:
            return
        period = (first.date.replace(day=28) + timedelta(days=4)).replace(day=1)
        later = next((month for month in batch.flows or [] if month.month == period and month.month <= now.date()), None)
        if not later:
            return
        item = next((f for f in later.categories if f.name == first.label.split(" · ")[0]), None)
        if not item:
            return
        change = item.netPurchases
        title = "后续跨境交易"
        text = f"境外净买入从 {first.value/100:+,.1f} 亿美元变为 {change/100:+,.1f} 亿美元。月份是统计期。"
    else:
        return
    product = change * first.value
    yield FollowUp(kind="capital", through=at_date(period), recordedAt=now, title=title, text=text,
                   outcome="support" if product > 0 else "challenge" if product < 0 else "mixed",
                   source=lead.sourceName, sourceUrl=first.url)


def etf_check(lead, data, now):
    if not lead.packet or not data:
        return
    history = sorted((f for f in lead.packet.facts if f.label == "ETF 份额净发行"), key=lambda f: f.date)
    if len(history) < 2:
        return
    last = history[-1]
    after = next((p for p in data if 89 <= (p.end-last.date).days <= 92 and p.end <= now.date()), None)
    if after:
        trend = (last.value - history[-2].value) * (after.issued - last.value)
        yield FollowUp(kind="etf", through=at_date(after.end), recordedAt=now, title="下一季 ETF 净发行",
                       text=f"季调年率从 {last.value:,.1f} 变为 {after.issued:,.1f} 十亿美元。该口径不代表实际季度流量。",
                       outcome="support" if trend > 0 else "mixed" if trend == 0 else "challenge",
                       source=lead.sourceName, sourceUrl=lead.sourceUrl)


def issuer_check(lead, batch, now):
    if not batch or not lead.packet or not lead.packet.facts:
        return
    period = max(f.date for f in lead.packet.facts)
    groups = {}
    discovery, bridge = apple_quarter(batch, now) if lead.topic == "AAPL" else (None, None)
    for f in batch.facts:
        observed = discovery.date() if discovery else f.filed
        if "单季" in f.basis and "非 GAAP" not in f.basis and observed and observed <= now.date():
            row = groups.setdefault((f.date, f.url, observed, f.basis, f.start), {})
            row[f.label] = f.value
            if bridge and f.date == bridge.current.end:
                row["经营现金流"] = bridge.current.operatingCash
    for (end, url, filed, basis, _), amounts in groups.items():
        if not (77 <= (end - period).days <= 105 and end <= filed and "净利率" in amounts):
            continue
        prior = [r for (d, _, _, b, _), r in groups.items() if 350 <= (end-d).days <= 380 and b == basis]
        if len(prior) != 1 or "净利率" not in prior[0] or amounts.get("净利润", 0) <= 0 or "经营现金流" not in amounts:
            continue
        delta = amounts["净利率"] - prior[0]["净利率"]
        ratio = amounts["经营现金流"] / amounts["净利润"]
        packet = Packet(focus="quality", facts=batch.facts, demo=False, subject=lead.packet.subject)
        cash = cash_conversion(packet, batch.facts[0].source) if not packet.evidence_issue(now) else None
        current_free = bridge.current.freeCash if bridge else cash.cash if cash and cash.quarter == end else None
        prior_free = bridge.comparator.freeCash if bridge else cash.priorCash if cash and cash.quarter == end else None
        conversion = ""
        prior_profit = prior[0].get("净利润", 0)
        if current_free is not None and prior_free is not None and prior_profit > 0:
            current = current_free / amounts["净利润"]
            previous = prior_free / prior_profit
            conversion = (f"自由现金流占净利润从上年同期 {previous:.1%} 变为 {current:.1%}，"
                          f"同比变化 {(current - previous) * 100:+.1f} 个百分点。")
        shortfall = current_free is not None and (current_free < 0 or current_free < .8 * prior_free)
        improving = delta > 0 and ratio >= 1 and not shortfall
        weak = (delta < 0 and ratio < .85) or shortfall
        # Mixed high-growth releases also test subsequent cash conversion.
        positive = lead.direction in ("opportunity", "mixed")
        outcome = ("mixed" if not improving and not weak else "support" if improving == positive else "challenge")
        yield FollowUp(kind="quarter", through=discovery or at_date(filed), recordedAt=now,
                       title=f"{ISSUERS[lead.topic]} 下一季盈利质量",
                       text=f"截至 {end} 单季净利率同比变化 {delta:+.2f} 个百分点，经营现金流为净利润的 {ratio:.2f} 倍。"
                            + ("单季现金流由前后累计金额相减。" if bridge else "")
                            + (f"扣除投资支出后余量 {current_free/1e8:,.2f} 亿美元，上年同期 {prior_free/1e8:,.2f} 亿美元。"
                               if current_free is not None else "") + conversion,
                       outcome=outcome, source=lead.sourceName, sourceUrl=url)
        return


def cycle_check(lead, batch, now, completed):
    """Follow each issuer once, even when its next quarter arrives after alert expiry."""
    from .research_public_packets import TOPICS, public_packet
    original = lead.packet
    key = lead.key()
    if (not original or original.focus != "capexCycle" or original.demo
            or all((key, "cycle" + name) in completed for name in CYCLE_SYMBOLS)
            or original.evidence_issue(now)):
        return
    rows, _ = assemble(dict.fromkeys(CYCLE_SYMBOLS, original.facts))
    for old in rows:
        name = old.symbol
        kind = "cycle" + name
        if (key, kind) in completed or (now.date() - old.end).days < 77:
            continue
        _, view = batch.get(batch.store, TOPICS[name][0], now)
        data = view.batch
        if (not data or data.historicalImport or data.historicalExtract or not view.fetchedAt
                or not lead.observedAt < view.fetchedAt <= now):
            continue
        state, packet = public_packet(batch.store, name, now, batch)
        if state != "ok" or not packet or packet.demo or packet.subject != "XNAS:" + name or packet.focus != "quality":
            continue
        next_period = quarter(name, packet.facts)
        if not next_period:
            continue
        new, _ = next_period
        if (not 77 <= (new.end - old.end).days <= 105 or not 77 <= (new.prior - old.prior).days <= 105
                or not lead.observedAt.date() < new.filed <= view.fetchedAt.date()):
            continue
        if name == "MSFT":
            before = old.remainingCash - old.priorRemainingCash
            after = new.remainingCash - new.priorRemainingCash
            change = (f"购置支出同比 {new.spendGrowth:+.1f}%。经营现金流扣除购置支出后，"
                      f"余量同比增减由原季 {before/1e8:+,.2f} 亿变为本季 {after/1e8:+,.2f} 亿美元。")
        else:
            before = round(old.cashToProfit - old.priorCashToProfit, 4)
            after = round(new.cashToProfit - new.priorCashToProfit, 4)
            change = (f"收入同比 {new.revenueGrowth:+.1f}%。经营现金流与净利润之比为 {new.cashToProfit:.3f} 倍，"
                      f"该比值同比变化由原季 {before:+.4f} 倍变为本季 {after:+.4f} 倍。")
        outcome = "support" if before * after > 0 else "challenge" if before * after < 0 else "mixed"
        yield FollowUp(kind=kind, through=at_date(new.filed), recordedAt=now,
                       title=f"{ISSUERS[name]} · 现金指标同比方向是否延续",
                       text=f"截至 {new.end} 单季，{change}仅核对现金指标的同比方向。",
                       outcome=outcome, source=ISSUERS[name] + "单季公告", sourceUrl=new.url)


def weather_check(lead, stations, now):
    if not stations or lead.topic not in ("grid", "gridDemand"):
        return
    hours = 6 if lead.level == "priority" or lead.topic == "gridDemand" else 3
    check = compare_weather(stations.temperatures, lead.observedAt, hours, now)
    if not check:
        return
    milder = check.state == "milder"
    if check.state == "mixed":
        note = "没有三个站点同时向同一方向变化至少 2℃，天气解释仍待核对。"
    elif (lead.direction == "risk" or lead.family.endswith("/low")) == milder:
        note = ("至少三站气温更温和，供暖或制冷需求下降可能是替代解释。" if milder else
                "至少三站气温偏离温和基准更远，温控需求增加可能是替代解释。")
    else:
        note = "气温变化与这次用电偏离方向不一致，仍不能排除天气影响。"
    stations_text = "、".join(f"{s.name} {s.departureChangeC:+.1f}℃" for s in check.stations)
    yield FollowUp(kind="gridWeather", through=check.through, recordedAt=now,
                   title="负荷窗口的气温核对",
                   text=(f"近 {hours} 小时气温距 18.3℃ 的平均绝对偏差较前一日同期变化，{stations_text}。"
                         + note + "机场实测温差不能衡量日前预测误差，也不能验证算力变化。"),
                   outcome="mixed", source="NOAA · METAR", sourceUrl=check.sourceUrl)


def context_checks(db, now):
    for grid, incident in links(db, now):
        hour = incident.observedAt.strftime("%m-%d %H:%M UTC")
        end = grid.observedAt.strftime("%m-%d %H:%M UTC")
        title = "计算服务公告与用电偏低时段相近"
        text = (f"{incident.sourceName}时间为 {hour}，标题提及弗吉尼亚相关区域和计算产品。"
                f"PJM 负荷窗口截至 {end}。公告时间不能确定故障起点，云区域无法直接对应供电分区。"
                "若为暂时中断，先核对恢复后的负荷，再判断需求是否变化。")
        for source, target in ((grid, incident), (incident, grid)):
            yield source.key(), FollowUp(kind="context_" + target.topic, through=target.observedAt,
                recordedAt=now, title=title, text=text, outcome="mixed", source=target.sourceName,
                sourceUrl=target.sourceUrl, relatedEventId=target.key())


def _append(db, key, item, completed):
    if (key, item.kind) in completed:
        return
    stamp = item.recordedAt.isoformat()
    db.execute("INSERT INTO radar_followup(event,kind,recorded,payload) VALUES(?,?,?,?)",
               (key, item.kind, stamp, item.model_dump_json()))
    db.execute("UPDATE radar_event SET updated=?,seen=NULL WHERE id=?", (stamp, key))
    completed.add((key, item.kind))


def statement_check(lead, batch, now):
    if not lead.sourceUrl or now - lead.observedAt < timedelta(days=5):
        return
    item = Headline(title=lead.observation, at=lead.observedAt, updatedOnly=False, url=lead.sourceUrl)
    if not statement_day(item, now):
        return
    pulse = read_pulse(item.at, batch, now)
    window = pulse.window
    if not window or not window.followingFive or not window.afterFive:
        return
    first, later, total = window.sameDay, window.followingFive, window.afterFive
    yield FollowUp(kind="policy5", through=at_date(total.through), recordedAt=now,
                   title="议息声明后五期 · 两年期利率持续性", outcome=assessment(window),
                   text=(f"{window.baseDate} 至声明日，两年期利率变化 {first.twoYearBp:+.1f} bp，"
                         f"随后五期变化 {later.twoYearBp:+.1f} bp，合计 {total.twoYearBp:+.1f} bp。"
                         f"全窗十年期实际利率变化 {total.realTenYearBp:+.1f} bp。"
                         "首日不足 3 bp 不作方向判断。日频变动不能归因于单一政策事件。"),
                   source="美国财政部 · 名义与实际利率", sourceUrl=pulse.treasuryUrl)


def tracked_rows(db, now, limit=400):
    return db.execute("""
        SELECT id,payload,opened,closed FROM radar_event
        WHERE opened>=? AND opened<=? AND coalesce(reason,'') NOT IN ('invalid','revised') AND json_valid(payload)
        AND NOT (coalesce(reason,'')='escalated' AND family LIKE 'gridDemand/%')
        AND (json_extract(payload,'$.category') != 'headline' OR json_extract(payload,'$.topic') IN ('fedStatement','issuerRelease','policyNotice'))
        ORDER BY opened DESC,id DESC LIMIT ?
    """, ((now - timedelta(days=180)).isoformat(), now.isoformat(), limit)).fetchall()


def record_followups(db, batch, now):
    from .research_public_packets import TOPICS
    from .research_chip_market import record as market_review
    quotes = read_document(db, "chips", now)
    history = study = stations = None
    rows = tracked_rows(db, now)
    completed = set(db.execute("""SELECT f.event,f.kind FROM radar_followup f
                               JOIN radar_event e ON f.event=e.id WHERE e.opened>=?""",
                               ((now - timedelta(days=180)).isoformat(),)))
    from .research_micron_timing import opportunity_review
    for key, item in opportunity_review(db, now):
        _append(db, key, item, completed)
    for key, item in context_checks(db, now):
        _append(db, key, item, completed)
    for key, raw, opened, _ in rows:
        try:
            lead = Lead.model_validate_json(raw)
        except (ValueError, RecursionError):
            continue
        if lead.key() != key or lead.observedAt > now:
            continue
        checks = []
        if lead.topic == "positions" and lead.packet and lead.packet.focus == "positionTurn":
            from .research_position_context import capture as capture_context
            capture_context(db, lead, datetime.fromisoformat(opened), now)
        if lead.topic == "weekReview" and (key, "weekFunding") not in completed:
            from .research_weekly import follow as weekly_check
            if study is None:
                study = read_document(db, "funding", now)
            checks.extend(weekly_check(lead, datetime.fromisoformat(opened), now,
                                       quotes.tape if quotes else None, study.funding if study else None))
        if lead.topic == "rateTransmission" and (key, "transmission5") not in completed:
            from .research_rate_transmission import follow as transmission
            if study is None:
                study = read_document(db, "funding", now)
            checks.extend(transmission(db, batch, lead, datetime.fromisoformat(opened), now,
                                       quotes.tape if quotes else None, study.funding if study else None))
        if lead.topic == "chipDivergence" and (key, "chipRates5") not in completed:
            from .research_chip_rates import follow as rate_review
            checks.extend(rate_review(db, batch, lead, datetime.fromisoformat(opened),
                                      quotes.tape if quotes else None, now))
        if lead.topic == "chipDivergence" and (key, "chipStrength2") not in completed:
            checks.extend(check_strength(db, batch, lead, datetime.fromisoformat(opened),
                                         quotes.tape if quotes else None, now))
        if quotes and quotes.tape:
            checks.extend(market_review(db, lead, datetime.fromisoformat(opened), now, quotes.tape, completed))
        if (lead.topic == "gridDemand" and now - lead.observedAt < 35 * 24 * HOUR
                and not all((key, k) in completed for k in ("gridDemand", "region", "demand6", "demand24"))):
            from .research_grid_demand import check as check_demand, persistence
            if history is None:
                history = read_hours(db, now)
            from .research_grid_sensitivity import capture
            from .research_grid_early import capture as capture_early
            from .research_grid_partial import capture as capture_pairs
            capture_early(db, lead, datetime.fromisoformat(opened), now, history[0])
            capture(db, lead, datetime.fromisoformat(opened), now, history[0])
            capture_pairs(db, lead, datetime.fromisoformat(opened), now, history[0])
            if (key, "gridDemand") not in completed:
                checks.extend(check_demand(lead, history[0], now))
            if (key, "demand6") not in completed or (key, "demand24") not in completed:
                for result, _, _ in persistence(lead, history[0], now):
                    if (key, result.kind.replace("repeatDemand", "demand")) not in completed:
                        checks.append(result)
            if (key, "region") not in completed:
                checks.extend(region_check(lead, *history, now))
        if (lead.topic == "gridAhead" and lead.outlook and lead.outlook.endAt <= now
                and now - lead.outlook.endAt < 35 * 24 * HOUR and (key, "gridAhead") not in completed):
            if history is None:
                history = read_hours(db, now)
            checks.extend(outlook_check(lead.outlook, history[0], now))
        if (lead.topic == "regional" and now - lead.observedAt <= 35 * 24 * HOUR
                and not all((key, k) in completed for k in ("regional6", "regional24"))):
            if history is None:
                history = read_hours(db, now)
            checks.extend(regional_followup(lead, *history, now))
        if lead.topic in ("grid", "gridDemand"):
            if lead.level == "priority" and not all((key, "power"+sym) in completed for sym in CYCLE_SYMBOLS):
                if baseline := capture_power(db, batch, lead, datetime.fromisoformat(opened), now):
                    checks.extend(follow_power(lead, baseline, batch, now, completed))
            if (key, "gridWeather") not in completed and now - lead.observedAt <= 18 * HOUR:
                if stations is None:
                    stations = read_document(db, "weather", now)
                for item in weather_check(lead, stations, now):
                    _append(db, key, item, completed)
        if lead.topic == "grid":
            if (now - lead.observedAt).days > 35 or all((key, k) in completed for k in ("region", "grid6", "grid24")):
                continue
            if history is None:
                history = read_hours(db, now)
            checks.extend(grid_check(lead, *history, now))
        if lead.topic == "sofrTail" and not all((key, k) in completed for k in ("sofrTail", "funding")):
            from .research_sofr_tail import check as tail_check
            if study is None:
                study = read_document(db, "funding", now)
            if study and study.funding:
                checks.extend(tail_check(lead, study.funding, now))
        if lead.topic == "reserves" or (lead.topic == "funding" and (key, "funding") not in completed):
            if study is None:
                study = read_document(db, "funding", now)
            if study and study.funding:
                if lead.topic == "reserves":
                    from .research_reserve_funding import capture
                    capture(db, lead, datetime.fromisoformat(opened), study.funding, now)
                if (key, "funding") not in completed:
                    checks.extend(funding_check(lead, study.funding, now))
        if lead.topic == "policySplit" and not all((key, t) in completed for t in ("nominal5", "split5")):
            from .research_policy_split import follow as split_check
            checks.extend(split_check(lead, datetime.fromisoformat(opened), batch, now))
        if lead.topic in ("issuerRelease", "policyNotice"):
            from .research_release_checks import follow as check_release
            checks.extend(check_release(lead, datetime.fromisoformat(opened), batch,
                                        quotes.tape if quotes else None, completed, now))
        if lead.topic == "fedStatement" and (key, "policy5") not in completed:
            checks.extend(statement_check(lead, batch, now))
        if lead.topic == "ticDivergence" and (key, "ticDivergence") not in completed:
            from .research_tic_divergence import follow as verify_tic
            if verified := verify_tic(lead, batch, datetime.fromisoformat(opened), now):
                checks.append(verified)
        if lead.topic == "capitalRotation" and (key, "rotation5") not in completed:
            from .research_rotation_rates import review
            checks.extend(review(db, batch, lead, datetime.fromisoformat(opened), now))
        if lead.topic == "capitalRotation" and (key, "rotation") not in completed:
            from .research_rotation import follow, monthly
            full = list(follow(lead, batch, now))
            if full:
                checks.extend(full)
            elif (key, "rotationMonth3") not in completed:
                checks.extend(monthly(lead, batch, datetime.fromisoformat(opened), now))
        if lead.topic == "etf" and (key, "treasuryQuarter") not in completed:
            from .research_treasury_demand import follow, plan_for
            if plan := plan_for(db, lead, datetime.fromisoformat(opened), now, batch=batch):
                prior = next((item for item in followups(db, key) if item.kind == "treasuryMonth"), None)
                checks.extend(follow(batch, plan, now, prior))
        if lead.topic == "capexCycle":
            checks.extend(cycle_check(lead, batch, now, completed))
        if lead.topic == "inflation":
            from .research_macro_turn import follow_market, follow_month, follow_quarter
            started = datetime.fromisoformat(opened)
            for kind, follow in (("macroMonth", follow_month), ("macroQuarter", follow_quarter)):
                if (key, kind) not in completed:
                    view = batch.get(batch.store, "fred", now)[1]
                    if item := follow(lead, view, started, now):
                        checks.append(item)
            if (key, "macroRates") not in completed:
                rates = batch.get(batch.store, "treasury", now)[1]
                tips = batch.get(batch.store, "tips", now)[1]
                if item := follow_market(lead, rates, tips, started, now):
                    checks.append(item)
        elif lead.topic in TOPICS:
            _, view = batch.get(batch.store, TOPICS[lead.topic][0], now)
            data = view.batch
            if data and view.state == "ok" and view.fetchedAt and view.fetchedAt <= now:
                if lead.topic in ("curve", "realRates"):
                    if lead.topic == "curve":
                        checks.extend(curve_check(lead, data.rates, now))
                    rates = batch.get(batch.store, "treasury", now)[1]
                    tips = batch.get(batch.store, "tips", now)[1]
                    if all(v.batch and v.state == "ok" and v.fetchedAt and v.fetchedAt <= now for v in (rates, tips)):
                        checks.extend(rate_check(lead, rates.batch.rates, tips.batch.tips, now))
                elif lead.topic == "reserves":
                    checks.extend(reserve_check(lead, data.reserves, now))
                elif lead.topic == "etf":
                    checks.extend(etf_check(lead, data.etf, now))
                elif lead.topic in ("flows", "positions"):
                    checks.extend(capital_check(lead, data, now))
                    if lead.topic == "positions":
                        capture_position(db, key, lead, data, now)
                elif lead.topic in ISSUERS:
                    if not data.historicalImport and not data.historicalExtract:
                        checks.extend(issuer_check(lead, data, now))
                    if lead.topic == "MU" and (key, "muCollection") not in completed and data.micronHalf:
                        from .research_micron_collection import follow, plan_for
                        plan = plan_for(db, lead, datetime.fromisoformat(opened), now)
                        if outcome := follow(plan, data, view.fetchedAt, now):
                            checks.append(outcome)
        for item in checks:
            _append(db, key, item, completed)


def followups(db, key):
    rows = db.execute("SELECT payload FROM radar_followup WHERE event=? ORDER BY recorded DESC,kind", (key,))
    return [FollowUp.model_validate_json(raw) for (raw,) in rows]
