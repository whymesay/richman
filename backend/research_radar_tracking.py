"""Read-only, per-hypothesis progress over the same universe as the scheduler."""
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from .models import UtcDatetime
from .research_capex import SYMBOLS
from .research_profit import ISSUERS as PROVIDERS
from .research_radar_followup import FollowUp, followups, tracked_rows
from .research_radar_power import read_baseline
from .research_rotation_rates import read_basis
from .research_treasury_demand import plan_for as treasury_plan
from .research_micron_collection import plan_for as collection_plan
from .research_strength import plan_for
from .research_radar_signals import ISSUERS, Lead


class Verification(BaseModel):
    kind: str
    question: str
    feed: str
    targetAt: UtcDatetime | None
    state: Literal["waiting", "missing", "support", "challenge", "mixed"]
    check: FollowUp | None


class ResearchTrack(BaseModel):
    id: str
    topic: str
    title: str
    openedAt: UtcDatetime
    observedAt: UtcDatetime
    closed: bool
    symbols: list[str]
    steps: list[Verification]


class Tracking(BaseModel):
    items: list[ResearchTrack]
    truncated: bool
    excluded: int


def questions(lead):
    topic = lead.topic
    when = lead.observedAt
    if topic == "gridAhead" and lead.outlook:
        yield "gridAhead", "三小时实测相对原同期基准是否也达到门槛？", "grid", lead.outlook.endAt
    elif topic == "gridDemand":
        for hours in (6, 24):
            yield (f"demand{hours}", f"{hours} 小时后的独立窗口内，三小时和六小时实测是否仍同向偏离历史同期？",
                   "grid", when + timedelta(hours=hours))
        yield "region", "原六小时窗口内，Dominion 是否比 PJM 其他地区同向偏离更多？", "dom", None
        yield "gridDemand", "补齐同一时段的日前预测后，实测是否仍持续同向偏离？", "grid", None
    elif topic == "regional":
        for hours in (6, 24):
            yield f"regional{hours}", f"{hours} 小时后分区用电是否仍同向分化？", "dom", when + timedelta(hours=hours)
    elif topic == "grid":
        for hours in (6, 24):
            yield f"grid{hours}", f"{hours} 小时后，滚动负荷是否仍同向偏离？", "grid", when + timedelta(hours=hours)
    elif topic == "sofrTail":
        yield "sofrTail", "随后两个配对日，第 99 百分位与 SOFR 之差是否仍高于或等于原门槛？", "funding", None
        yield "funding", "压力是否扩散至整体利差？随后两个配对日 SOFR 减 IORB 是否均达到原门槛？", "funding", None
    elif topic in ("reserves", "funding"):
        if topic == "reserves":
            for i in (1, 2):
                yield f"reserve{i}", f"第 {i} 周，准备金相对原基准是否仍同向变化？", "h41", when + timedelta(weeks=i)
        yield "funding", "随后两个配对日的 SOFR 与 IORB 利差是否均偏高？", "funding", None
    elif topic == "policySplit":
        yield "nominal5", "原窗口结束后第五个配对日，十年期名义收益率是否仍在声明前基准的同一侧？", "treasury", None
        yield "split5", "发现预警后第五个配对日，十年期实际收益率是否仍在声明前基准的同一侧？", "tips", None
    elif topic == "issuerRelease":
        yield "noticeMarket", "本机发现后，半导体指数随后五个交易日相对表现如何？", "chips", None
        yield "noticeFiling", "后续财季的营收与经营现金流是否同步增长？", "nvidia_ir", None
    elif topic == "policyNotice":
        yield "noticeMarket", "本机发现后，随后五个报价间隔的短端与长端利率如何变化？", "treasury", None
    elif topic == "fedStatement":
        yield "policy5", "五期后，两年期利率是否保留声明日全部变化？", "treasury", None
    elif topic == "ticDivergence":
        yield "ticDivergence", "下一完整季度，境外美股合计与扣除官方机构后的净买入是否仍各自保持原方向？", "tic", None
    elif topic == "capitalRotation":
        yield "rotation", "下一个完整季度，ETF 和 TIC 的股债交易变化是否延续分化？", "etf", None
    elif topic == "positions":
        yield "capital", "下一期同一合约的杠杆净仓变化是否同向？", "cftc", None
    elif topic == "flows":
        yield "capital", "次月境外净买入美国长期证券合计是否同号？", "tic", None
    elif topic == "etf":
        yield "etf", "下季度 ETF 份额净发行的环比方向是否延续？", "etf", None
    elif topic == "inflation":
        yield "macroRates", "首次发现后，十年期通胀补偿代理经过五个配对间隔，变化是否与原 CPI 环比同向？", "tips", None
        yield "macroMonth", "次月 CPI 环比是否延续原方向？同时列出失业率变化。", "fred", None
        rising = lead.packet and len(lead.packet.facts) >= 3 and lead.packet.facts[2].value > 0
        test = "物价累计转负且失业率上升" if rising else "物价累计转正且失业率下降"
        yield "macroQuarter", f"原三个月物价趋势能否延续？若随后三个月{test}，记为反证。", "fred", None
    elif topic == "curve":
        yield "decomposition", "原五期名义变化中实际利率是否同向贡献至少一半？", "tips", None
        yield "curve", "再过五期，十年期名义利率是否延续变化？", "treasury", None
    elif topic == "weekReview":
        from .research_chip_market import close
        from .research_weekly import next_window
        first, last, _ = next_window(when.date())
        yield ("weekFunding", f"{first} 至 {last}，隔夜融资利差是否收窄且半导体跑赢纳斯达克 100？"
               "等待首尾交易日同日利差与收盘价。", "funding", close(last))
    elif topic == "rateTransmission":
        from .research_chip_market import close, shift
        target = close(shift(when.date(), 5))
        yield ("transmission5", "随后五个交易日，实际利率与隔夜利差是否同向，半导体相对表现是否反向？"
               "等待相同起止日的利差发布。", "funding", target)
    elif topic == "realRates":
        yield "real5", "再过五个可配对间隔，实际利率是否延续变化？", "tips", None
    elif topic == "capexCycle":
        for symbol in SYMBOLS:
            metric = "扣除购置支出后的现金余量" if symbol == "MSFT" else "经营现金流与净利润之比"
            yield "cycle" + symbol, f"{ISSUERS[symbol]}下季{metric}是否延续原同比方向？", PROVIDERS["XNAS:" + symbol], None
    elif topic in ISSUERS:
        yield "quarter", f"{ISSUERS[topic]}下季净利率与现金转换是否支持原判断？", PROVIDERS["XNAS:" + topic], None


def track(lead, opened, closed, checks, now, baseline=None, rotation=None, strength=None, treasury=None, collection=None):
    done = {item.kind: item for item in checks if item.recordedAt <= now and item.through <= now}
    steps = []
    for kind, label, feed, at in questions(lead):
        result = done.pop(kind, None)
        missing = ((lead.topic == "inflation" and now - opened > timedelta(
            days={"macroRates": 35, "macroMonth": 75, "macroQuarter": 150}[kind]))
                   or (kind == "noticeMarket" and now - opened > timedelta(days=35))
                   or (kind == "noticeFiling" and now - opened > timedelta(days=165))
                   or (lead.topic == "ticDivergence" and now - opened > timedelta(days=150))
                   or (lead.topic == "policySplit" and now - opened > timedelta(days=35))
                   or (lead.topic == "weekReview" and now - lead.observedAt > timedelta(days=21))
                   or (lead.topic == "rateTransmission" and now - lead.observedAt > timedelta(days=35))
                   or (lead.topic == "sofrTail" and now - lead.observedAt > timedelta(days=35))
                   or (lead.topic in ("grid", "regional", "gridDemand") and now - lead.observedAt > timedelta(days=35))
                   or (lead.topic == "gridAhead" and at and now - at >= timedelta(days=35)))
        state = result.outcome if result else "missing" if missing else "waiting"
        steps.append(Verification(kind=kind, question=label, feed=feed, targetAt=at, state=state, check=result))
    if collection:
        result = done.pop("muCollection", None)
        question = (f"美光下季营收能否保持在 {collection.sales/1e8:,.2f} 亿美元以上（含），"
                    f"应收余额降至 {collection.receivables/1e8:,.2f} 亿美元以下，且应收调整转正、"
                    "剔除其他非流动负债调整后经营现金流仍能覆盖净利润？")
        steps.append(Verification(kind="muCollection", question=question, feed="micron_ir", targetAt=None,
                                  state=result.outcome if result else "missing" if now - opened > timedelta(days=150)
                                  else "waiting", check=result))
    if treasury:
        for kind, feed, label, days in [
            ("treasuryMonth", "tic", f"{treasury.nextMonth:%Y-%m} 境外中长期国债交易是否转为净买入？", 80),
            ("treasuryQuarter", "etf", f"截至 {treasury.quarterEnd}，境外国债季度净买入是否为正，"
             "且 ETF 国债净取得季调年率不低于上季？", 150),
        ]:
            check = done.pop(kind, None)
            steps.append(Verification(kind=kind, question=label, feed=feed, targetAt=None,
                                      state=check.outcome if check else "missing" if now - opened > timedelta(days=days)
                                      else "waiting", check=check))
    if lead.topic == "capitalRotation":
        check = done.pop("rotation5", None)
        if rotation:
            from .research_rotation import direction
            condition = "下降至少 3 bp" if direction(lead.packet.facts) == -1 else "变化幅度小于 3 bp"
            label = f"较预警时的 {rotation.rows[-1].sessionDate}，五期后十年期实际利率是否{condition}？"
        else:
            label = "预警时是否有可验证的十年期实际利率基准？"
        steps.insert(0, Verification(kind="rotation5", question=label, feed="tips", targetAt=None,
                                     state=check.outcome if check else "waiting" if rotation else "missing", check=check))
    if lead.topic == "chipDivergence":
        from .research_chip_market import anchor, close, shift, DELAY
        target = close(shift(lead.observedAt.date(), 5)) + DELAY
        if strength:
            early = done.pop("chipStrength2", None)
            steps.append(Verification(kind="chipStrength2", question="实际利率上行时，半导体能否在两日内上涨并跑赢？",
                                      feed="tips", targetAt=close(strength.due) + DELAY, check=early,
                                      state="mixed" if early else "missing" if now >= target
                                      else "waiting"))
        rate_result = done.pop("chipRates5", None)
        steps.append(Verification(kind="chipRates5", question="原观察日后五个交易日，实际利率上升是否伴随半导体相对落后？",
                                  feed="tips", targetAt=target, check=rate_result,
                                  state=rate_result.outcome if rate_result else
                                  "missing" if now - opened > timedelta(days=40) else "waiting"))
        for n in (1, 5):
            kind = f"chips{n}"
            check = done.pop(kind, None)
            through = close(shift(anchor(opened), n)) + DELAY
            steps.append(Verification(kind=kind, question=f"预警后首个收盘至第 {n} 个交易日，半导体指数相对表现如何？",
                                      feed="chips", targetAt=through,
                                      state=check.outcome if check else "missing" if now - through > timedelta(days=30)
                                      else "waiting", check=check))
    if baseline:
        for row in baseline.rows:
            sym = row.symbol
            kind = "power" + sym
            label = "购置支出" if sym == "MSFT" else "收入"
            check = done.pop(kind, None)
            steps.append(Verification(
                kind=kind, question=ISSUERS[sym] + "下季" + label + "增速和现金转换有何变化？",
                feed=PROVIDERS["XNAS:" + sym], targetAt=None,
                state="mixed" if check else "missing" if (now.date() - row.end).days > 170 else "waiting", check=check))
    # Region and weather may add context, but a missing optional feed is never a negative result.
    for kind, result in done.items():
        steps.append(Verification(kind=kind, question=result.title, feed="", targetAt=None, state=result.outcome, check=result))
    if steps:
        return ResearchTrack(id=lead.key(), topic=lead.topic, title=lead.title, openedAt=opened, observedAt=lead.observedAt,
                             closed=closed, symbols=lead.symbols, steps=steps)


def tracking(db, now):
    items, excluded = [], 0
    rows = tracked_rows(db, now, limit=401)
    for key, raw, opened, closed in rows[:400]:
        try:
            lead = Lead.model_validate_json(raw)
            if lead.key() != key or lead.observedAt > now:
                excluded += 1
                continue
            baseline = read_baseline(db, lead, datetime.fromisoformat(opened), now)
            rotation = read_basis(db, lead, datetime.fromisoformat(opened), now)
            early = plan_for(db, lead, datetime.fromisoformat(opened), now)
            item = track(lead, datetime.fromisoformat(opened), bool(closed), followups(db, key), now,
                         baseline, rotation, early, treasury_plan(db, lead, datetime.fromisoformat(opened), now),
                         collection_plan(db, lead, datetime.fromisoformat(opened), now))
            if item:
                items.append(item)
        except (ValueError, RecursionError):
            excluded += 1
    return Tracking(items=items, truncated=len(rows) > 400, excluded=excluded)
