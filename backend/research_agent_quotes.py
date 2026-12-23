"""Comparable point-in-time observations for read-only markets and perpetual futures."""

from .research_analysis import key
from .research_models import CalculationTrace, EvidenceItem


BOOK_FORMULA = "本次同结果盘口中点（%）− 上一次可比盘口中点（%）"
FUTURES_FORMULA = "本次合约指标值 − 上一次可比合约指标值"
QUOTE_FORMULAS = (BOOK_FORMULA, FUTURES_FORMULA)


def same_quote(topic: str, current: EvidenceItem, earlier: EvidenceItem) -> bool:
    """A changed rule or outcome is a new series, never an observation of the old series."""
    if (current.kind != earlier.kind or not current.observedAt or not earlier.observedAt
            or current.value is None or earlier.value is None or not current.unit or not current.title
            or (current.title, current.unit, current.source) != (earlier.title, earlier.unit, earlier.source)):
        return False
    if current.kind == "probability":
        market, previous = current.polymarket, earlier.polymarket
        if (not market or not previous or current.unit != "%" or not (market.rulesText or "").strip()
                or market.model_dump(exclude={"association"}) != previous.model_dump(exclude={"association"})):
            return False
        outcome = current.title.rpartition(" · ")[2]
        return bool(outcome and topic == f"{market.conditionId}:{outcome}" and
                    all(0 <= row.value <= 100 and (not market.marketEndUtc or row.observedAt < market.marketEndUtc)
                        for row in (current, earlier)))
    if current.kind != "derivative" or current.instruments != earlier.instruments:
        return False
    symbol, _, field = topic.partition(":")
    label = {"mark": "永续标记价格", "funding": "最近资金费率", "interest": "永续未平仓量"}.get(field)
    base = symbol.removesuffix("USDT")
    return bool(symbol.endswith("USDT") and base and label and current.title == f"{symbol} {label}"
                and current.instruments == [f"CRYPTO:{base}-USDT"]
                and current.unit == {"mark": "USDT", "funding": "%", "interest": base}[field]
                and all(abs(row.value) <= 100 if field == "funding" else row.value > 0 for row in (current, earlier)))


def quote_change(topic: str, current: EvidenceItem, earlier: EvidenceItem) -> EvidenceItem | None:
    if (not same_quote(topic, current, earlier) or current.observedAt <= earlier.observedAt
            or earlier.id == current.id):
        return None
    probability = current.kind == "probability"
    formula = BOOK_FORMULA if probability else FUTURES_FORMULA
    # Reports store marketplace midpoints on a 0–100 scale. Never apply a
    # second conversion or treat the difference as a probability of settlement.
    delta = current.value - earlier.value
    if probability:
        delta = round(delta, 12)
    detail = (f"对比 {earlier.observedAt.isoformat()} 和 {current.observedAt.isoformat()} 的两次快照。"
              "归档间隔可能不同，不能推断期间的变化路径。")
    if probability:
        detail += "两次均为同一结果的盘口中点，规则与截止时间一致。报价不代表实际发生概率或最终结算。"
    elif topic.endswith(":funding"):
        detail += "最近资金费率是报价时点的读数，不能视为两次独立结算或累计收益。"
    return EvidenceItem(
        id=key("quote-change", topic, current.id, earlier.id, current.observedAt, earlier.observedAt,
               current.value, earlier.value, current.source, current.unit, current.title, formula),
        kind="calculation", source=current.source, observedAt=current.observedAt,
        title=f"{current.title} · {'盘口中点变化' if probability else '快照差额'}",
        instruments=[] if probability else current.instruments, value=delta,
        unit="个百分点" if current.unit == "%" else current.unit, detail=detail,
        calculation=CalculationTrace(formula=formula, inputEvidenceIds=[current.id, earlier.id]),
    )
