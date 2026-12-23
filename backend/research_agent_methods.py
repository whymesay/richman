"""Method-specific counterpoints for constrained quantitative reviews."""

from .research_agent_calculations import (
    DRAWDOWN_CHANGE, DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA, MACRO_FORMULA, OBSERVATION_FORMULA,
    RETURN_FORMULA, SPREAD_FORMULA,
    VOLATILITY_CHANGE, VOLUME_FORMULA,
)
from .research_agent_macro import REVISION_LABELS
from .research_agent_quotes import BOOK_FORMULA, FUTURES_FORMULA
from .research_filing_comparison import FILING_FORMULA
from .research_models import EvidenceItem, Input


class MethodChoice(Input):
    ref: str
    limit: str


LIMITS = {
    "intraday": "收盘样本看不到盘中低点，实际持有过程中的跌幅可能更深。",
    "horizon": "更换起止交易日可能改变这段表现，不能直接外推至下一段。",
    "path": "相同的起止收益可能对应不同的中间路径，仍需核对期间回撤。",
    "benchmark": "只与选定基准作比较，换用行业或其他同类基准，强弱排序可能改变。",
    "dispersion": "相邻样本的差值只反映这两个窗口，不能据此判断统计显著性。",
    "outlier": "此前均量受极端交易日影响，换用中位数衡量，活跃程度可能不同。",
    "participants": "成交量记录撮合数量，无法据此识别交易方身份或资金净流向。",
    "restatement": "对照列可能经过重述，与上期首次披露的口径未必相同。",
    "single_source": "两列来自同一份申报，不能视为两个独立来源。",
    "single_day": "只比较了当期与此前的均量，无法据此判断下一期是否仍会高于均量。",
    "turnover": "按成交数量计算的倍数不能代替成交金额的变化。",
    "distribution": "同样的区间收益差可能来自少数几个交易日，不能说明每期相对强弱一致。",
    "price_only": "只核对价格表现，不含分红和交易费用，实际持有回报可能不同。",
    "persistence": "一组可比期间的差额不能验证该变化在后续申报中会持续。",
    "single_check": "一次条件核查只能说明这一组观测的关系，无法判断长期预测表现。",
    "alternatives": "两次读数之间的变化可能有多种解释，单独核对方向无法识别原因。",
    "duration": "最大跌幅只表示幅度，无法单独说明从低点恢复至峰值需要多久。",
    "snapshots": "两次快照之间可能出现短时反向变化，端点无法还原期间的路径。",
    "irregular": "报价采集间隔不固定，差额不能当作固定周期的变化速度。",
    "midpoint": "盘口中点不等于可成交价格，价差和深度仍会影响实际成交。",
    "settlement": "报价只反映当时盘口，不能作为事件实际发生概率或结算依据。",
    "single_contract": "这里只比较同一合约的读数，未核对其他交易场所的同期报价。",
    "revision": "同一归档版本的历史读数可能已修订，不能用来还原当时的首次披露。",
    "publication": "统计期和公开发布时间可能不同，不能据此认定市场当时已知道该读数。",
    "macro_path": "端点变化不足以说明后续观测能否延续同一方向。",
}
ALLOWED = {
    OBSERVATION_FORMULA: ("single_check", "alternatives"),
    BOOK_FORMULA: ("snapshots", "midpoint", "settlement", "irregular"),
    FUTURES_FORMULA: ("snapshots", "irregular", "single_contract"),
    MACRO_FORMULA: ("revision", "publication", "macro_path"),
    **dict.fromkeys(REVISION_LABELS, ("revision", "publication", "macro_path")),
    RETURN_FORMULA: ("path", "horizon", "price_only"),
    SPREAD_FORMULA: ("benchmark", "horizon", "distribution"),
    VOLUME_FORMULA: ("outlier", "participants", "single_day", "turnover"),
    DRAWDOWN_FORMULA: ("intraday", "horizon", "duration"),
    END_DRAWDOWN_FORMULA: ("intraday", "horizon"),
    DRAWDOWN_CHANGE: ("intraday", "dispersion"),
    VOLATILITY_CHANGE: ("dispersion", "horizon"),
    FILING_FORMULA: ("restatement", "single_source", "persistence"),
}


def review_choices(evidence: list[EvidenceItem], measured: set[str], draft: dict) -> dict[str, dict[str, str]]:
    """Offer only limitations applicable to a signed measurement and absent from the draft."""
    used = [claim["text"] for claims in ("summary", "risks", "nextChecks", "pendingJudgments")
            for claim in draft["reading"].get(claims, [])]
    choices = {}
    for index, item in enumerate(evidence, 1):
        ref = f"E{index}"
        if ref not in measured or not item.calculation:
            continue
        available = {
            code: LIMITS[code] for code in ALLOWED.get(item.calculation.formula, ())
            if not any(LIMITS[code] in text for text in used)
        }
        if available:
            choices[ref] = available
    return choices
