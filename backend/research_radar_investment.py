"""Join three verified issuer packets without passing any headlines or personal data."""
from datetime import timedelta

from .research_capex import SUBJECT, SYMBOLS, assemble
from .research_claude import Packet
from .research_radar_signals import Lead, at_date


def investment(packets, now):
    inputs = {}
    for name in SYMBOLS:
        source = packets.get(name)
        if (not source or source.subject != "XNAS:" + name or source.demo or source.focus != "quality"
                or source.evidence_issue(now)):
            return None
        inputs[name] = source.facts
    rows, facts = assemble(inputs)
    if not rows:
        return None
    latest = max(row.filed for row in rows)
    if not 0 <= (now.date() - latest).days < 8 or any((now.date() - row.filed).days > 90 for row in rows):
        return None
    packet = Packet(subject=SUBJECT, focus="capexCycle", purpose="radar", facts=facts, demo=False)
    if packet.evidence_issue(now):
        return None
    cloud, chip, memory = rows
    burden = cloud.cashBurden - cloud.priorCashBurden
    expansion = cloud.spendGrowth >= 20 and burden >= 3
    cut = cloud.spendGrowth <= -15 and burden <= -3
    if not (expansion or cut):
        return None
    suppliers = (chip, memory)
    growing = sum(row.revenueGrowth >= 15 for row in suppliers)
    shrinking = sum(row.revenueGrowth <= -10 for row in suppliers)
    strained = [row.symbol for row in suppliers
                if row.cashToProfit < .85 or row.cashToProfit - row.priorCashToProfit <= -.2]
    squeezed = cloud.remainingCash < cloud.priorRemainingCash
    # Ambiguous or unconfirmed changes stay local. A fresh expansion plus broad
    # supplier growth, or an actual cut with falling sales, warrants a review.
    priority = (expansion and growing == 2) or (cut and shrinking >= 1)
    direction = ("risk" if cut and shrinking else
                 "opportunity" if expansion and growing == 2 and not strained and not squeezed else "mixed")
    if expansion:
        title = ("云厂商扩张与供应商回款分化" if growing == 2 and (strained or squeezed)
                 else "云厂商投入与供应商收入同步增长" if growing == 2 else "云厂商投入增加，供应商确认尚不完整")
        thesis = ("若供应商回款追上利润，且微软投资后的现金余量企稳，可进一步研究设备与存储扩张的持续性。"
                  "先比较回款、存货和交付，避免把收入增长直接当成盈利空间。")
        check = "若下一季微软购置支出转为同比下降，或两家供应商收入转弱且回款仍落后，撤销扩张延续假设。"
    else:
        title = "云厂商购置支出收缩，核对供应商订单风险"
        thesis = "若购置放缓但云服务收入和回款稳定，可核对资本效率改善。若供应商同步收缩，先查库存风险。"
        check = "若下季微软投入恢复增长，供应商收入、回款也持续改善，撤销收缩延续假设。"
    note = (f"微软购置支出同比 {cloud.spendGrowth:+.1f}%，占经营现金流比重变化 {burden:+.1f} 个百分点，"
            f"扣除购置支出的现金余量同比 {(cloud.remainingCash-cloud.priorRemainingCash)/1e8:+,.1f} 亿美元。"
            f"英伟达、美光收入分别同比 {chip.revenueGrowth:+.1f}%、{memory.revenueGrowth:+.1f}%，"
            f"经营现金流分别为净利润的 {chip.cashToProfit:.2f}、{memory.cashToProfit:.2f} 倍。")
    return Lead(family="capexCycle", topic="capexCycle", category="earnings",
                level="priority" if priority else "watch", direction=direction,
                title=title, observation=note, observedAt=at_date(latest),
                expiresAt=at_date(latest) + timedelta(days=8), packet=packet,
                chain=["微软整体购置投入", "加速器与存储厂商的收入", "经营现金流能否覆盖利润"],
                opportunity=thesis,
                alternative="三家公司财季不同，购置口径覆盖全部业务。收入还受产品定价、非云客户和交货时点影响。没有直接采购关系或订单金额证据。",
                invalidation=check, horizon="各公司下一份可比单季公告分别核对", symbols=list(SYMBOLS),
                sourceName="三家公司 · 单季公告对照", sourceUrl=None)
