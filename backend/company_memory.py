"""Build a bounded, inspectable set of company-only evidence for a saved review or model call."""

from datetime import date
from hashlib import sha256

from .company_financials import Filing
from .company_records import (
    Citation, Commitment, CompanyProfile, CompanyRecord, ConnectionNote, Memo, Milestone, Rationale, Review,
)
from .research_earnings_archive import EarningsCalendar
from .research_models import Claim, EvidenceItem, FinancialEvent, Reading, Thesis


RATIONALE_LIMIT = 5

_LABELS = {
    "watch": "待验证", "supported": "得到支持", "challenged": "受到挑战", "invalidated": "已失效",
    "pending": "待核验", "met": "已兑现", "partial": "部分兑现", "missed": "未兑现", "withdrawn": "已撤回",
    "peer": "竞争对手", "supplier": "上游", "customer": "下游",
}


def citations(records: list[CompanyRecord], originals: dict[str, CompanyRecord], filings: list[Filing],
              events: list[FinancialEvent], earnings: EarningsCalendar, theses: list[Thesis]) -> list[Citation]:
    items = []

    def add(key: str, title: str, detail: str, day: date, source: str, url=None):
        items.append(Citation(id=key, title=title, detail=detail, date=day, source=source, url=str(url) if url else None))

    active = [r for r in records if not r.archived]
    for kind, limit in (("profile", 1), ("rationale", RATIONALE_LIMIT), ("commitment", 4), ("review", 3),
                        ("memo", 2), ("event", 3), ("link", 2)):
        for record in [r for r in active if r.data.kind == kind][:limit]:
            row = record.data
            key = f"{record.id}.{record.revision}"
            source = "个人记录"
            day = record.at.date()
            url = getattr(row, "url", None)
            if isinstance(row, CompanyProfile):
                title, detail = row.industry, f"{row.business}；优势：{row.advantage}；风险：{row.risk}"
            elif isinstance(row, Rationale):
                first = originals[record.id]
                if first.revision != record.revision:
                    original = first.data
                    add(f"{first.id}.{first.revision}", f"最初判断 · {original.title}",
                        f"{original.note}；观察：{original.indicator}；失效：{original.invalidation}",
                        first.at.date(), source, original.url)
                title = f"投资逻辑 · {_LABELS[row.status]} · {row.title}"
                detail = f"{row.note}；观察：{row.indicator}；失效：{row.invalidation}；下次 {row.due}"
            elif isinstance(row, Commitment):
                title = f"管理层承诺 · {_LABELS[row.status]} · {row.title}"
                detail = f"{row.speaker}，{row.issued} 提出，{row.due} 到期。{row.target}。{row.result or '待核验'}"
                url = row.resultUrl or row.url
            elif isinstance(row, Review):
                title = "个人复盘"
                detail = f"{row.conclusion}；反证：{row.challenge}；下次：{row.nextCheck}"
            elif isinstance(row, Memo):
                title = f"历史研判（待复核）· {row.question}"
                source = "历史模型输出" if row.method == "local_model" else "历史整理"
                detail = " ".join(c.text for c in row.reading.summary + row.reading.risks)[:600] or row.reading.headline
            elif isinstance(row, Milestone):
                title, detail, day = row.title, row.impact, row.day
            elif isinstance(row, ConnectionNote):
                title = f"{_LABELS[row.relation]} · {row.target} · {row.segment}"
                detail = f"{row.mechanism}；观察：{row.signal}"
            else:
                continue
            add(key, title, detail, day, source, url)
    for thesis in theses[:2]:
        add(f"theme-{thesis.id}.{thesis.revision}", f"投资主题 · {thesis.title}",
            "；".join(h.text for h in thesis.hypotheses), thesis.updatedAt.date(), "投资主题")
    for period in ("quarter", "annual"):
        candidates = [f for f in filings if f.period == period]
        if not candidates:
            continue
        current = candidates[0]
        prior = next((f for f in candidates if f.source == current.source and f.revenueBasis == current.revenueBasis and 350 <= (current.end-f.end).days <= 380), None)
        for row in (current, prior):
            if not row:
                continue
            figures = [("收入", row.revenue), ("毛利润", row.gross), ("营业利润", row.operating),
                       ("净利润", row.net), ("经营现金流", row.cash), ("资本开支", row.capex)]
            detail = ("采集日，非披露日 · " if not row.filedKnown else "") + ("营业口径 · " if row.revenueBasis == "operating" else "") + "百万美元 · " + "，".join(f"{name} {value:g}" for name, value in figures if value is not None)
            add(f"{period}-{row.end}", f"{'单季' if period == 'quarter' else '全年'} · 截至 {row.end}",
                detail, row.filed, row.reference, row.url)
    actuals = [r for r in earnings.rows if r.confirmed and r.estimate and r.actualAvailableAt and r.epsMethod and r.currency
               and r.estimate.eps is not None and r.actualEps is not None and r.fiscalPeriod and r.fiscalYear]
    for row in sorted(actuals, key=lambda r: r.date, reverse=True)[:1]:
        add(f"eps-{row.id}", f"{row.fiscalYear} {row.fiscalPeriod} 每股收益 · {row.epsMethod}",
            f"{row.estimate.capturedAt.date()} 预期 {row.estimate.eps}，实际 {row.actualEps} {row.currency}",
            row.date, row.source, row.sourceUrl)
    for event in events[:4]:
        label = {"official": "公告", "report": "报道", "rumor": "传闻未核实"}[event.nature]
        add(f"event-{event.id}", f"{label} · {event.title}", event.evidence[0].title if event.evidence else event.title,
            event.publishedAt.date(), label, event.evidence[0].url if event.evidence else None)
    return items[:36]


def context_id(items: list[Citation]) -> str:
    return sha256("\n".join(item.model_dump_json() for item in items).encode()).hexdigest()


def model_inputs(items: list[Citation]) -> list[EvidenceItem]:
    # Reuse the model's per-request alias map. No source URLs, holdings or account data.
    return [EvidenceItem(id=c.id, kind="fundamental", title=c.title[:220], detail=c.detail[:270],
                         source=c.source, eventDate=c.date) for c in items]


def digest(items: list[Citation]) -> Reading:
    def claim(c: Citation) -> Claim:
        return Claim(text=f"{c.title} · {c.detail}"[:450], evidenceIds=[c.id])

    checks = [c for c in items if c.title.startswith(("投资逻辑 ·", "管理层承诺 ·", "个人复盘"))]
    risks = [c for c in checks if c.title.startswith(("投资逻辑 · 受到挑战", "投资逻辑 · 已失效", "管理层承诺 · 未兑现",
                                                     "管理层承诺 · 部分兑现", "管理层承诺 · 已撤回"))]
    facts = [c for c in items if c not in checks and c.source not in ("历史模型输出", "历史整理")]
    return Reading(headline="公司研究摘录", summary=[claim(c) for c in (facts or checks or items)[:5]],
                   risks=[claim(c) for c in risks[:5]], nextChecks=[claim(c) for c in checks[:5]])
