import logging
from hashlib import sha256
from os import getenv
from urllib.parse import urlsplit

from apprise import Apprise, AppriseResultStatus

from .research_materials import FinancialMetric
from .research_models import ResearchReport, Signal


logger = logging.getLogger("uvicorn.error.richman.notifications")


def brief_notifier_from_env() -> Apprise | None:
    return notifier_from_env("RICHMAN_BRIEF_NOTIFICATION_URLS")


def notifier_from_env(variable: str) -> Apprise | None:
    urls = getenv(variable, "").split()
    if not urls:
        return None

    # Apprise plugins can include raw credentials in their diagnostic logs.
    logging.getLogger("apprise").disabled = True
    notifier = Apprise()
    for position, url in enumerate(urls, start=1):
        if not notifier.add([url]):
            logger.warning("Invalid brief notification URL at position %d", position)
    return notifier if notifier else None


def research_notifiers_from_env() -> dict[str, Apprise]:
    urls = getenv("RICHMAN_RESEARCH_NOTIFICATION_URLS", "").split()
    if urls:
        logging.getLogger("apprise").disabled = True
    channels = {}
    for position, url in enumerate(dict.fromkeys(urls), start=1):
        notifier = Apprise()
        if notifier.add([url]):
            channels[sha256(url.encode()).hexdigest()] = notifier
        else:
            logger.warning("Invalid research notification URL at position %d", position)
    return channels


def research_report_base_url() -> str:
    url = getenv("RICHMAN_RESEARCH_APP_URL", "").strip().rstrip("/") or "http://localhost:5173"
    try:
        parts = urlsplit(url)
        if (parts.scheme in ("http", "https") and parts.hostname and parts.username is None
                and not parts.query and not parts.fragment and not any(char.isspace() for char in url)):
            return url
    except ValueError:
        pass
    raise ValueError("Invalid RICHMAN_RESEARCH_APP_URL")


def _financial_change(metric: FinancialMetric) -> str:
    unit = "%" if metric.unit == "%" else f" {metric.unit}"
    current = f"本期 {metric.value:,.2f}{unit}"
    if metric.previousValue is None:
        return f"{metric.label}（{current}，缺少对照值）"
    direction = metric.direction_statement() or f"{metric.label}持平"
    return f"{direction}（{current}，对照 {metric.previousValue:,.2f}{unit}）"


def research_notification_body(report: ResearchReport, signal: Signal, thesis_id: str | None, base_url: str, *, tracked: bool = False) -> str:
    refs = set(signal.evidenceIds)
    events = [event for event in report.events if any(item.id in refs for item in event.evidence)]
    topics = dict.fromkeys([
        *(review.title for review in report.theses if review.thesisId == thesis_id or not refs.isdisjoint(review.evidenceIds)),
        *(topic for event in events for topic in event.topics),
    ])
    if signal.kind == "probability":
        current = next((item for item in report.evidence if item.id == signal.evidenceIds[0]), None)
        association = current.polymarket.association if current and current.polymarket else None
        if association and association.topic:
            topics[association.topic] = None
    instruments = signal.instruments
    detail = signal.detail
    if tracked and signal.kind == "probability" and current is not None and current.polymarket is not None:
        rules = current.polymarket.rulesText
        detail += f"\n原始判定规则 · {(rules[:420] + '…' if len(rules) > 420 else rules) if rules else '暂不可用'}"
        if current.url:
            detail += f"\n合约详情 · {base_url}{current.url}"
        if report.method == "local_model" and report.reading.summary:
            summary = " ".join(claim.text for claim in report.reading.summary)
            detail += f"\nAI 观察 · {summary[:210]}"
        if report.reading.nextChecks:
            checks = " ".join(claim.text for claim in report.reading.nextChecks)
            detail += f"\n待核证据 · {checks[:180]}"
    affected = ""
    if signal.kind in ("event", "thesis"):
        cited = [item for item in report.evidence if item.id in refs]
        if not instruments:
            instruments = list(dict.fromkeys(asset for item in cited for asset in item.instruments))
        if not instruments:
            instruments = list(dict.fromkeys(asset for event in events for asset in event.instruments))
        changes = dict.fromkeys(_financial_change(metric) for item in cited if item.material
                                for metric in item.material.financials)
        if changes:
            detail = "。".join([*changes, detail])

        hypotheses = {}
        for review in report.theses:
            for hypothesis in review.hypothesisReviews:
                if any(not refs.isdisjoint(match.evidenceIds) for match in hypothesis.invalidationMatches):
                    hypotheses[f"「{hypothesis.text}」的挑战线索"] = None
                if not refs.isdisjoint(hypothesis.supportEvidenceIds):
                    hypotheses[f"「{hypothesis.text}」的支持线索"] = None
        if hypotheses:
            affected = f"受影响的假设 · {'、'.join(hypotheses)}\n"

    assets = "、".join(instruments) or "未确认"
    themes = "、".join(topics) or "暂无明确关联"
    return (f"Richman · {signal.title}\n标的 · {assets}\n变化与关注理由 · {detail}\n"
            f"{affected}相关主题 · {themes}\n报告 · {base_url}/history/{report.id}")


async def send_research_notification(notifier: Apprise, body: str) -> bool:
    with await notifier.async_notify(body=body, timeout=10) as result:
        return len(result) > 0 and all(
            (attempts := delivery.attempts) and attempts[-1].status == AppriseResultStatus.SUCCESS for delivery in result
        )


async def notify_brief(notifier: Apprise, instrument_id: str) -> None:
    with await notifier.async_notify(body=f"Richman 的 {instrument_id} 解读已生成。", timeout=10) as result:
        if len(result) == 0:
            logger.warning("Brief notification dispatch %s", result.status.name)
        for delivery in result:
            attempts = delivery.attempts
            status = attempts[-1].status if attempts else delivery.status
            level = logging.INFO if status == AppriseResultStatus.SUCCESS else logging.WARNING
            logger.log(level, "Brief notification %s %s", delivery.name, status.name)
