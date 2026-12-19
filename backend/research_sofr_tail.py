"""Local early observation. Compare the upper tail and headline with fixed pre-event thresholds."""
from datetime import timedelta
from statistics import median

from .research_funding import Funding, SOFR


def gap(point):
    return round((point.band.p99 - point.sofr) * 100, 4)


def cutoffs(study):
    upper = median(gap(p) for p in study.points[:-5])
    return upper, max(upper + 5, 10), max(study.baselineBp + 5, 10)


def early(study: Funding):
    from .research_radar_signals import Lead, at_date

    if study.state != "normal" or not all(p.band for p in study.points):
        return None
    base, threshold, headline = cutoffs(study)
    last = study.points[-1]
    hits = sum(gap(p) >= threshold for p in study.points[-5:])
    # An existing headline alert has precedence. Don't describe normalization as a precursor.
    if gap(last) < threshold or hits < 2 or any(p.spreadBp >= headline for p in study.points[-5:]):
        return None
    observed = at_date(last.day)
    return Lead(
        family="sofrTail", topic="sofrTail", category="rates", level="watch", direction="mixed",
        observedAt=observed, expiresAt=observed + timedelta(days=6),
        title="回购高利率端抬升，整体利差仍在门槛内",
        observation=(f"{last.day} 第 99 百分位比 SOFR 高 {gap(last):g} bp，此前 20 个配对日中位差为 {base:g} bp。"
                     f"近 5 日有 {hits} 日达到 {threshold:g} bp，SOFR 减 IORB 为 {last.spreadBp:+g} bp。"),
        chain=["少部分回购利率相对偏高", "检查分布是否持续拉宽", "验证整体融资利差是否跟随"],
        opportunity="若高端回落且整体利差仍低于门槛，下调对广泛融资压力的关注。若整体利差跟随上行，再查短期融资依赖。",
        alternative="国债交割、抵押品差异及季末头寸调整均可能造成短时分化。高端变化不能识别借款机构或信用状况。",
        invalidation=f"随后两个配对日 SOFR 减 IORB 均低于原门槛 {headline:g} bp，反驳压力扩散假设。",
        horizon="随后两个配对日", symbols=["XLF", "KRE"], sourceName="纽约联储与联储理事会 · 回购利率分布",
        sourceUrl=SOFR, tailWindow=study,
    )


def check(lead, study, now):
    from .research_radar_followup import FollowUp
    from .research_radar_signals import at_date

    frozen = lead.tailWindow
    if not frozen or study.state == "stale" or lead.topic != "sofrTail":
        return
    valid = early(frozen)
    if not valid or valid.key() != lead.key():
        return
    day = lead.observedAt.date()
    points = [p for p in study.points if day < p.day < now.date()]
    if len(points) < 2 or points[1].day > day + timedelta(days=7) or not any(p.day == day for p in study.points):
        return
    _, threshold, headline = cutoffs(frozen)
    for kind, title, a, b, cutoff in [
        ("funding", "整体融资利差", points[0].spreadBp, points[1].spreadBp, headline),
        ("sofrTail", "回购高端利差", *[gap(p) if p.band else None for p in points[:2]], threshold),
    ]:
        if a is None or b is None:
            continue
        hits = int(a >= cutoff) + int(b >= cutoff)
        yield FollowUp(
            kind=kind, through=at_date(points[1].day), recordedAt=now,
            title=title + ("两次均低于门槛", "一次达到门槛", "两次均达到门槛")[hits],
            text=(f"{points[0].day}、{points[1].day} {title}分别为 {a:+g}、{b:+g} bp，"
                  f"原门槛 {cutoff:g} bp。只检验" + ("利差是否扩散。" if kind == "funding" else "高端是否持续偏离。")),
            outcome=("challenge", "mixed", "support")[hits], source=lead.sourceName, sourceUrl=SOFR,
        )



def prior_packet(db, through, now):
    """Only a validated local observation published before the new reference observation."""
    from .research_claude import Packet
    from .research_public import PublicFact
    from .research_radar_signals import Lead, at_date

    row = db.execute("""SELECT id,payload,opened FROM radar_event
                        WHERE family='sofrTail' AND observed < ? AND observed >= ?
                        AND opened <= ? AND coalesce(reason,'') NOT IN ('invalid','revised')
                        ORDER BY observed DESC LIMIT 1""",
                     (at_date(through).isoformat(), at_date(through - timedelta(days=7)).isoformat(),
                      now.isoformat())).fetchone()
    if not row:
        return
    try:
        lead = Lead.model_validate_json(row[1])
    except (ValueError, RecursionError):
        return
    frozen = lead.tailWindow
    if not frozen or not (original := early(frozen)) or original.key() != row[0] or original != lead:
        return
    last = frozen.points[-1]
    if not 1 <= (through - last.day).days <= 7 or not last.day.isoformat() < row[2][:10] <= through.isoformat():
        return
    _, threshold, headline = cutoffs(frozen)
    facts = [
        PublicFact(label=label, value=value, unit="bp", date=last.day, source="SOFR", url=SOFR,
                   basis="早期观察 · 当时数据与本机筛选门槛")
        for label, value in (("原高端利差", gap(last)), ("原高端利差门槛", threshold),
                             ("原整体利差", last.spreadBp), ("原整体利差门槛", headline))
    ]
    return Packet(subject="回购高端先行变化 · 触发日快照", focus="funding", facts=facts, demo=False)
