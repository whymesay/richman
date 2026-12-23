"""Rules for model-written text. Structured numeric facts are resolved from the archive separately."""

import re
from unicodedata import normalize

_CHINESE_NUMBER = "〇零一二两三四五六七八九十百千万亿半"
_NUMERIC_UNIT = re.compile(
    rf"百分之\s*[\d{_CHINESE_NUMBER}]|(?:[\d{_CHINESE_NUMBER}]|\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|hundred))"
    r"\s*(?:%|‰|倍|(?:个\s*)?(?:百分点|基点)|个\s*点|成|pp(?![a-z\d_])|x(?![a-z\d_])|"
    r"(?:per\s*cent(?:age points?)?|basis points?|bps?)\b)", re.I,
)
_RATIO_METRIC = re.compile(r"毛利率|净利润?率|利润率|收益率|回报率|概率|\b(?:margin|returns?|probability)\b", re.I)
_RATIO_NUMBER = re.compile(rf"\d+(?:\.\d+)?|(?:为|达|升至|降至|提高|下降)\s*[{_CHINESE_NUMBER}]+")
_DATE_MENTION = re.compile(r"(?<!\d)\d{4}[-/]\d{1,2}[-/]\d{1,2}(?!\d)|\d{4}年\d{1,2}月\d{1,2}日")
_HORIZON = re.compile(
    r"(?<![.\d])\d+\s*(?:个\s*)?(?:交易日|次\s*(?:(?:和|及|与|、)\s*\d+\s*次\s*){0,5}(?:有效|完整|可比)?观测"
    r"|观测期|期|日|天|周|月|季度|年)"
)
_SERIES_CODE = re.compile(r"(?<![A-Za-z0-9._])(?:DGS2|DGS10|T10Y2Y)(?![A-Za-z0-9._])")
CAUSAL_TEXT = re.compile(r"^因|因为|由于|导致|驱动|归因|得益于|源于|带动|推动|归咎|可以解释|可能解释|\b(?:because|due to|driven by|caused by)\b", re.I)


def without_calendar_mentions(text: str) -> str:
    """Dates and observation horizons may label a qualitative comparison."""
    return _HORIZON.sub(" ", _DATE_MENTION.sub(" ", text))


def _numeric_statement(text: str) -> bool:
    # Digits inside a series identifier are not reported yields. Keep
    # percentage, amount and unit checks on the original unmodified text.
    labels_removed = _SERIES_CODE.sub(" ", without_calendar_mentions(text))
    return bool(_NUMERIC_UNIT.search(text) or (_RATIO_METRIC.search(text) and _RATIO_NUMBER.search(labels_removed)))


UNVERIFIED_VALUE = "数值口径未核实。只写定性判断，金额、价格和比率请引用原始证据。"


LINK = re.compile(r"(?:https?://|www\.|file://|javascript:|data:(?:text|image)/)[^\s，。；、）]+", re.I)
_TRADE_COMMAND = re.compile(
    r"稳赚|必涨|必跌|保证(?:盈利|收益|回报)|保本保收益|无风险套利|"
    r"(?:^|[，。！？：\s]|建议|适合|应该|务必|立即|现在|请|可以|趁机|择机|逢低|逢高|直接|马上|满仓)"
    r"(?:买入|卖出|加仓|减仓|清仓|建仓|抄底|做空|做多|下单|止盈|止损)|"
    r"(?:^|[.!?。！？]\s*)(?:please\s+)?(?:buy|sell|short)\s+(?!pressure\b|volume\b|interest\b|ratio\b)[a-z]{1,8}\b|"
    r"\b(?:(?:strong|must|should|recommend)\s+(?:buy|sell|short)|(?:buy|sell)\s+now|guaranteed\s+returns?)\b", re.I,
)
_AMOUNT = re.compile(
    r"\d\.\d|(?:[$¥€£]|\b(?:USD|CNY|EUR|USDT)\b)\s*[+-]?\s*\d|"
    r"[\d零一二两三四五六七八九十百千万亿]\s*(?:[万亿])?\s*(?:美元|美金|元|美分|欧元|人民币|万股|亿股|USD|CNY|USDT|EUR)"
    r"|(?:收于|收报|报收于|报价达到)\s*[$¥€£]?\s*[+-]?\d"
    r"|(?:收盘(?:价)?|报价|价格|目标价|市值|营收|净利润|成交量|资金费率)\s*(?:为|是|约|达|升至|降至|跌至|突破|报|收于)?\s*[$¥€£]?\s*[+-]?\d",
    re.I,
)


_PLACEHOLDER = re.compile(r"<(?:额外的证据局限|初稿未提及的一项证据局限|对象和定性判断|观察与对照的方向|反例和限制|下次具体检查条件|具体的证据缺口)>")


def prose_issue(text: str) -> str | None:
    clean = re.sub("[\u200b-\u200f\ufeff]", "", normalize("NFKC", text)).strip()
    if _PLACEHOLDER.search(clean):
        return "请把模板占位符替换为本次证据支持的具体判断。"
    if not clean or LINK.search(clean) or _TRADE_COMMAND.search(clean):
        return "只写研究判断与证据缺口，不得包含链接、交易指令或收益承诺。"
    if _numeric_statement(clean) or _AMOUNT.search(without_calendar_mentions(clean)):
        return UNVERIFIED_VALUE
    return None
