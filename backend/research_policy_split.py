"""Cross-check a verified FOMC release against overnight and Treasury repricing."""
from datetime import date, timedelta

from pydantic import BaseModel, Field, FiniteFloat

from .market import NEW_YORK
from .models import UtcDatetime
from .research_fomc import statement_url
from .research_funding import SOFR, IORB
from .research_policy_path import SUBJECT, completed_windows
from .research_public import PublicFact, treasury_url


class PolicyQuote(BaseModel):
    day: date
    twoYearPct: FiniteFloat = Field(ge=-20, le=100)
    sofr: FiniteFloat = Field(ge=-10, le=50)
    iorb: FiniteFloat = Field(ge=-10, le=50)


class PolicyFunding(BaseModel):
    publishedAt: UtcDatetime
    quotes: list[PolicyQuote] = Field(min_length=7, max_length=7)

    def moves(self):
        first, last = self.quotes[0], self.quotes[-1]
        two, sofr, iorb = (round((getattr(last, k) - getattr(first, k)) * 100, 6)
                           for k in ("twoYearPct", "sofr", "iorb"))
        return two, sofr, iorb, round(sofr - iorb, 6)

    def valid(self, packet, now):
        if (not packet or packet.focus != "policyPath" or packet.demo or len(packet.facts) != 12
                or self.publishedAt > now or packet.evidence_issue(now)):
            return False
        dates = [r.day for r in self.quotes]
        if (self.publishedAt.astimezone(NEW_YORK).date() != dates[1]
                or dates[-1] >= now.astimezone(NEW_YORK).date()
                or any(not 1 <= (b - a).days <= 5 for a, b in zip(dates, dates[1:]))
                or [dates[0], dates[1], dates[-1]] != [f.date for f in packet.facts[:6:2]]):
            return False
        two, sofr, iorb, _ = self.moves()
        real = packet.facts[7].value + packet.facts[10].value
        return (abs(iorb) >= 10 and sofr * iorb > 0 and abs(two) >= 5 and abs(real) >= 5
                and two * iorb < 0 and real * iorb < 0)

    def evidence(self):
        from .research_claude import Packet
        start, end = self.quotes[0].day, self.quotes[-1].day
        definitions = [
            ("两年期美债收益率变化", "treasury", treasury_url(end.year)),
            ("担保隔夜融资利率变化", "nyfed:SOFR", SOFR),
            ("准备金余额利率变化", "board:IORB", IORB),
            ("隔夜融资利差变化", "spread:SOFR-IORB", SOFR),
        ]
        facts = [PublicFact(label=label, unit="bp", start=start, date=end, value=value,
                            basis="声明前一次至声明后第五次配对观测 · 端点相减", source=key, url=url)
                 for value, (label, key, url) in zip(self.moves(), definitions)]
        return Packet(subject="议息前后 · 两年期收益率与隔夜利率", focus="funding", demo=False, facts=facts)


def signal(batch, now):
    from .research_claude import Packet
    from .research_radar_feeds import read_document
    from .research_radar_policy import statement_day
    from .research_radar_signals import Lead, at_date
    fed = read_document(batch.db, "fed", now)
    money = read_document(batch.db, "funding", now)
    if not fed or not money or not money.funding or money.funding.state == "stale":
        return
    published = max((h.at for h in fed.headlines if statement_day(h, now)), default=None)
    if not published or now - published > timedelta(days=20):
        return
    day = published.astimezone(NEW_YORK).date()
    views = [batch.get(batch.store, key, now)[1] for key in ("treasury", "tips")]
    if any(v.state != "ok" or not v.batch or not v.fetchedAt or v.fetchedAt > now
           or v.batch.historicalImport or v.batch.historicalExtract for v in views):
        return
    rates, tips = views[0].batch.rates, views[1].batch.tips
    if not rates or not tips:
        return
    facts, _ = completed_windows([day], rates, tips)
    if not facts:
        return
    start, end = facts[0].date, facts[4].date
    if (end > min(v.fetchedAt.date() for v in views) or (now.date() - end).days >= 7
            or (end - day).days > 12 or money.funding.points[-1].day >= now.date()):
        return
    # Reject any missing or extra date on either market, including an hour/day
    # of publication lag. Never pair a fixing by its release date.
    bonds = [p for p in rates if start <= p.sessionDate <= end]
    financing = [p for p in money.funding.points if start <= p.day <= end]
    days = [p.sessionDate for p in bonds]
    if len(days) != 7 or days != [p.day for p in financing] or days != [
            p.sessionDate for p in tips if start <= p.sessionDate <= end]:
        return
    packet = Packet(subject=SUBJECT, focus="policyPath", facts=facts, demo=False, purpose="radar")
    frame = PolicyFunding(publishedAt=published, quotes=[
        PolicyQuote(day=f.day, twoYearPct=r.twoYearPct, sofr=f.sofr, iorb=f.iorb)
        for r, f in zip(bonds, financing)])
    if not frame.valid(packet, now):
        return
    two, sofr, iorb, spread = frame.moves()
    real = facts[7].value + facts[10].value
    lead = Lead(topic="policySplit", family="policySplit", category="rates", level="priority",
                direction="mixed", observedAt=at_date(end), expiresAt=at_date(end) + timedelta(days=7),
                title="议息窗口 · 隔夜利率与美债收益率反向变化",
                observation=(f"{day} 发布声明。{start} 至 {end}，SOFR 变化 {sofr:+g} bp，IORB 变化 {iorb:+g} bp，"
                             f"两者利差变化 {spread:+g} bp。两年期美债收益率变化 {two:+g} bp，"
                             f"十年期实际收益率变化 {real:+g} bp。"),
                chain=["声明日期", "隔夜利率与基准利差", "两年期美债", "十年期实际收益率"],
                opportunity=("若实际收益率继续回落且融资利差没有扩大，可再检验长久期资产的估值压力是否减轻。"
                             if real < 0 else "若实际收益率仍上行，跟踪现金充足、较少依赖再融资的企业。"),
                alternative="隔夜利率可能跟随准备金利率调整。期限溢价与增长预期也会影响长端，日频数据无法识别政策因果。",
                invalidation="若后续实际收益率收回本窗口的变化，停止外推原分歧。",
                horizon="下一组五个配对观测", symbols=["SHY", "TIP", "QQQ"],
                sourceName="美联储声明 · 美国财政部与隔夜融资对照", sourceUrl=statement_url(day),
                packet=packet, policyFunding=frame)
    # A release earns one investigation. A later vintage must not silently
    # replace any leg of the frozen observation or queue a duplicate debit.
    old = batch.db.execute("SELECT id FROM radar_event WHERE family='policySplit' AND observed=?",
                           (lead.observedAt.isoformat(),)).fetchone()
    if not old or old[0] == lead.key():
        return lead


def _pairs(lead, opened, batch, now):
    from .research_real_rates import paired_history

    frame = lead.policyFunding
    if (not frame or not lead.observedAt <= opened <= now or not frame.valid(lead.packet, opened)
            or now - opened > timedelta(days=35)):
        return
    views = [batch.get(batch.store, key, now)[1] for key in ("treasury", "tips")]
    if any(v.state != "ok" or not v.batch or not v.fetchedAt or v.fetchedAt > now
           or v.batch.historicalImport or v.batch.historicalExtract for v in views):
        return
    nominal, real = views[0].batch.rates, views[1].batch.tips
    if not nominal or not real:
        return
    origin = frame.quotes[0].day
    cutoff = min(now.astimezone(NEW_YORK).date() - timedelta(days=1), *(v.fetchedAt.date() for v in views))
    rows = [r for r in paired_history(nominal, real) if origin <= r.sessionDate <= cutoff]
    if [r.sessionDate for r in rows[:7]] != [p.day for p in frame.quotes]:
        return
    aligned = []
    for item in rows[1:]:
        if not item.connected:
            break
        aligned.append(item)
    if len(aligned) < 6:
        return
    facts = lead.packet.facts
    revised = any((r.nominalPct, r.realPct) != (facts[i*2].value, facts[i*2+1].value)
                  for i, r in enumerate((rows[0], rows[1], rows[6])))
    return aligned[6:], revised


class ReversalPoint(BaseModel):
    day: date
    nominalPct: FiniteFloat
    realPct: FiniteFloat
    gapBp: FiniteFloat
    beforeDiscovery: bool


class PolicyReversal(BaseModel):
    baseDate: date
    basePct: FiniteFloat
    endDate: date
    endPct: FiniteFloat
    revised: bool
    points: list[ReversalPoint] = Field(max_length=5)


def reversal(lead, opened, batch, now):
    source = _pairs(lead, opened, batch, now)
    if not source:
        return
    rows, revised = source
    base, end = lead.packet.facts[0], lead.packet.facts[4]
    return PolicyReversal(baseDate=base.date, basePct=base.value, endDate=end.date, endPct=end.value,
                          revised=revised, points=[] if revised else [
                              ReversalPoint(day=r.sessionDate, nominalPct=r.nominalPct, realPct=r.realPct,
                                            gapBp=round((r.nominalPct-base.value)*100, 6),
                                            beforeDiscovery=r.sessionDate <= opened.astimezone(NEW_YORK).date())
                              for r in rows[:5]])


def follow(lead, opened, batch, now):
    """Separate a fixed event-time window from the five observations after discovery."""
    from .research_radar_followup import FollowUp
    from .research_radar_signals import at_date
    from .research_public import tips_url

    source = _pairs(lead, opened, batch, now)
    if not source:
        return
    rows, revised = source
    facts = lead.packet.facts
    before, end = facts[0], facts[4]
    if len(rows) >= 5:
        fifth = rows[4]
        gap = round((fifth.nominalPct - before.value)*100, 6)
        if revised:
            outcome, text = "mixed", "原窗口观测被修订，暂停比较。"
        elif fifth.sessionDate <= opened.astimezone(NEW_YORK).date() or before.value == end.value:
            outcome, text = "mixed", "窗口结束时尚未建档，或原窗口名义收益率持平。仅留作背景。"
        else:
            outcome = "support" if gap * (end.value - before.value) > 0 else "challenge"
            text = (f"原窗口从 {before.value:.2f}% 变为 {end.value:.2f}%。其后第五个配对日 "
                    f"{fifth.sessionDate} 为 {fifth.nominalPct:.2f}%，相对声明前基准 {gap:+g} bp。")
        yield FollowUp(kind="nominal5", through=at_date(fifth.sessionDate), recordedAt=now, outcome=outcome,
                       title="议息窗口后五期 · 长端名义收益率是否保留原方向",
                       text=text + "这是事件窗口对照，不计算预警后的交易收益。",
                       source="美国财政部 · 十年期名义收益率", sourceUrl=treasury_url(fifth.sessionDate.year))
    after = [r for r in rows if r.sessionDate > opened.astimezone(NEW_YORK).date()]
    if len(after) < 5:
        return
    last = after[4]
    initial = round(facts[5].value - facts[1].value, 6)
    remaining = round((last.realPct - facts[1].value) * 100, 6)
    outcome = "mixed" if revised else "support" if remaining * initial > 0 else "challenge"
    text = ("原窗口收益率已修订，暂停判断方向。" if revised else
            f"原窗口前一观测为 {facts[1].value:.2f}%。发现预警后的第五个配对日 {last.sessionDate}，"
            f"十年期实际收益率为 {last.realPct:.2f}%，相对窗口前变化 {remaining:+g} bp。")
    yield FollowUp(kind="split5", through=at_date(last.sessionDate), recordedAt=now, outcome=outcome,
                   title="议息分歧复核 · 实际收益率是否保留原方向",
                   text=text + "仅检查长端实际利率方向，不判断资产收益。",
                   source="美国财政部 · 十年期实际收益率", sourceUrl=tips_url(last.sessionDate.year))
