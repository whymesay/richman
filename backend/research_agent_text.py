"""Language safeguards shared by generated drafts, final reviews and archived research."""

from collections.abc import Iterator
import re
from unicodedata import normalize

from .research_agent_calculations import (
    DRAWDOWN_CHANGE, DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA, RETURN_FORMULA, SPREAD_FORMULA,
    VOLATILITY_CHANGE, VOLUME_FORMULA, drawdown_bounds,
)
from .research_agent_macro import ACROSS, MACRO_FORMULA, REVISION, REVISION_LABELS, WITHIN
from .research_agent_methods import LIMITS
from .research_agent_quotes import BOOK_FORMULA, FUTURES_FORMULA
from .research_agent_windows import periods_in, session_date_in
from .research_filing_comparison import FILING_FORMULA
from .research_models import AgentComparison, EvidenceItem, Reading
from .research_prose import CAUSAL_TEXT, UNVERIFIED_VALUE, prose_issue


class QualityError(ValueError):
    """Only fixed, non-sensitive diagnostics may be returned to the model or user."""


_UNCERTAIN = re.compile(r"若|如果|是否|假设|可能|推测|预计|未来|下次|下期|尚未|不确定|无法|不能|未必|难以|不代表|并非|不意味")
_VOLUME_CLAIM = re.compile(
    r"(?:放量|缩量)(?!信号待|与否)|(?:成交量|交易量|量能)(?:未|仅|同步|明显|微幅|持续|有所|单日|大幅|小幅|显著){0,4}"
    r"(?:放大|扩大|萎缩|收缩|增加|减少|增长|上升|下降|回落|下滑|超过|超出|突破|高于|低于|不及|略增|未超|等于)"
)
_PERSISTENT_VOLUME = re.compile(
    r"(?:持续|连续|逐日|连日|多日|每天)(?:性|明显|显著)?(?:放量|缩量)|"
    r"(?:成交量|交易量|量能)(?:近期|近日|近来|最近|呈现)?(?:持续|连续|逐日|连日|多日|每天)"
    r"(?:性|明显|显著|地)?(?:放大|增长|扩大|萎缩|缩小|收缩|上升|下降|高于|低于|超过|增加|减少|走高|走低)"
)
_RISK_CHANGE = re.compile(
    r"(波动率|最大回撤)(?:较(?:前期|此前|上期|前一窗口|上一窗口)|环比|明显|显著|持续|大幅|小幅|有所|继续|出现){0,3}"
    r"(未|没有)?(?:显著|明显)?(上升|提高|升高|抬升|增加|扩大|加深|下滑|下降|降低|回落|收窄|减小|变浅|持平)"
)
_RISK_COMPARISON = re.compile(
    r"(?<!期末)(最大回撤|回撤|波动率)(?:较前(?:一等长窗口|期|\d+期)|环比|略有|略微|有所|继续|小幅|大幅){0,3}"
    r"(未|没有)?(加深|变浅|升高|降低|上升|下降|持平)"
)
_UNBROKEN_PRICE = re.compile(r"(?:收盘价?|价格|股价)(?:持续|逐日|每天|一路|连续)(上涨|上升|走高|下跌|下降|走低)")
_MONEY_FLOW = re.compile(r"(?:主力|机构|资金|外资|游资)(?:明显|持续|大幅|主动|正在|开始|加速)?(?:净)?(?:流入|流出|买入|卖出|进场|离场|吸筹|出逃)")
_FILING_NAMES = {
    "营收": "营业收入", "毛利率": "GAAP毛利率", "库存": "期末库存", "经营现金流": "经营活动现金流量净额",
}
_FILING_LABEL = r"(营业收入|营收|营业利润|净利润|GAAP毛利率|毛利率|期末库存|库存|购置固定资产支出|经营活动现金流量净额|经营现金流)"
_FILING_CHANGE = re.compile(
    _FILING_LABEL + r"(?:同比|较上年同期|较去年同期|较对照列|有所|出现|明显|大幅|小幅|持续){0,3}"
    r"(上升|增长|增加|提高|下降|下滑|减少|降低|持平)(?!率|目标|预期|假设|空间|的可能)"
)
_FILING_DIRECTIONS = {"上升": 1, "增长": 1, "增加": 1, "提高": 1, "下降": -1, "下滑": -1, "减少": -1, "降低": -1, "持平": 0}


_COMPARE = r"(未|没有|不)?(高于|低于|等于|不及|超过|超出|突破|与)"
_AVERAGE = re.compile(
    r"(?:成交量|交易量|量能)(?:明显|略微|小幅|大幅|仍|当期){0,2}" + _COMPARE
    + r"(?:此前|过去|前期|前)?(\d+|二十|五|十|六十)?(?:期|日|个交易日)?(?:平均成交量|均量|均值)(持平|相同)?"
)
_NEGATED_VOLUME = re.compile(r"(?:未|没有|并无|不|无|缺乏|缺少)(?:伴随|伴有|出现|见|得到|同步)?$")
_VOLUME_MOVE = re.compile(
    r"(缺少|缺乏|没有|尚无|不见|并非|未|不|无)?(?:获|见|伴随|得到|出现|明显|同步|有效){0,3}"
    r"(放量|缩量)(?!信号待|与否|预期|风险|可能)"
)
_FILING_COMPARE = re.compile(_FILING_LABEL + _COMPARE + r"(?:上年同期|去年同期|对照列|对照日)(持平|相同)?")
_QUOTE_COMPARE = re.compile(
    r"(盘口中点|盘口报价|隐含概率|合约价格|标记价格|资金费率|未平仓量)" + _COMPARE
    + r"(?:前次|上次|上一)(?:可比)?快照(持平|相同)?"
)
_MACRO_COMPARE = re.compile(_COMPARE + r"(?:同一归档版本的|同版)?期初读数(持平|相同)?")


def _wrong_comparison(actual: set[int], negation: str, word: str, equal: str) -> bool:
    if len(actual) != 1 or word == "与" and not equal:
        return False
    expected = 0 if word in ("等于", "与") else -1 if word in ("低于", "不及", "缩量") else 1
    return (expected in actual) == bool(negation)


def _check_volume(clause: str, volumes: list[float]) -> None:
    if _PERSISTENT_VOLUME.search(clause):
        raise QualityError("当期成交量与历史均量的比较不能证明持续放量或缩量。请只概括当期表现。")
    comparisons = []
    for match in _AVERAGE.finditer(clause):
        neg, word, count, equal = match.groups("")
        if word == "与" and not equal:
            continue
        if _NEGATED_VOLUME.search(clause[:match.start()]):
            neg = "" if neg else "未"
        comparisons.append((neg, word, count, equal))
    if not comparisons and not _VOLUME_CLAIM.search(clause):
        return
    if not volumes:
        raise QualityError("成交量判断须在同一条结论引用 volume_window 的复算指标。若没有，请只说已核对的价格变化。")
    signs = {(v > 1) - (v < 1) for v in volumes}
    if any(count and count not in ("20", "二十") for _, _, count, _ in comparisons):
        raise QualityError("成交量仅与此前 20 期的均量比较，请核对所引窗口长度。")
    if (any(_wrong_comparison(signs, neg, word, equal) for neg, word, _, equal in comparisons)
            or any(_wrong_comparison(signs, neg, word, "") for neg, word in _VOLUME_MOVE.findall(clause))):
        raise QualityError("成交量相对均量的方向与所引倍数不符。请按 computedReadings 直接写成交量高于、低于"
                           "或等于此前20期均量，避免使用放量确认等含混表述。")


def check_prose(text: str) -> None:
    if issue := prose_issue(text):
        raise QualityError(issue)


PLACEHOLDER_LIMIT = ("请在 limitations 中写出实际缺失的证据、期间或对照。不能照抄占位符。"
                     "若仍缺资料，请继续选择 insufficient。")
CAUSAL_LIMIT = "因果解释须列入 pendingJudgments，并给出核实条件。"


def check_limitation(text: str) -> None:
    check_prose(text)
    if _wording(text) in {"具体缺口", "缺少的具体资料", "具体的证据缺口"}:
        raise QualityError(PLACEHOLDER_LIMIT)
    if text.strip().lower() in LIMITS:
        raise QualityError("局限代码不能单独作为缺口说明。如果证据不充分，保留 insufficient，"
                           "用中文说明缺少哪些资料。仅在核实通过的复核中可用 counterexample.limit 选择代码。")


def _asserts_cause(text: str, *, check: bool) -> bool:
    """A test of an explicitly open question is not a causal assertion."""
    for clause in re.split(r"[，,。；;！？!?]", text):
        if not (cause := CAUSAL_TEXT.search(clause)):
            continue
        if check and re.search(r"(?:核对|核查|验证|检验|检查|追踪|跟踪|查明|评估|确认|观察).{0,60}(?:是否|能否)",
                               clause[:cause.start()]):
            continue
        return True
    return False


def _wording(text: str) -> str:
    return re.sub(r"[\W_]+", "", normalize("NFKC", text)).casefold()


def check_revision(draft: Reading, revised: Reading) -> None:
    """A full rewrite must add information to the finding or counterpoint.

    A new heading, reordered sections or swapped citations cannot by
    themselves establish that the independent challenge contributed anything.
    """
    earlier = {_wording(item.text) for item in
               [*draft.summary, *draft.risks, *draft.nextChecks, *draft.pendingJudgments]}
    if not any(_wording(item.text) not in earlier for item in [*revised.summary, *revised.risks]):
        raise QualityError("复核不能照抄初稿。请在结论或反例中加入有证据的修订。"
                           "若有 auditTemplate，可逐项核对方向并补充另一项有引用的局限。")


def check_content(reading: Reading, by_id: dict[str, EvidenceItem], *, automatic: bool) -> None:
    """Check local citations and text on publication and before reusing an archived conclusion."""
    if not reading.summary:
        raise QualityError("缺少有证据支持的研究结论，需人工复核。")
    check_prose(reading.headline)
    if CAUSAL_TEXT.search(reading.headline):
        raise QualityError("标题只能概括已核对的定性判断，去掉数字或因果推断。")
    for part in ("summary", "risks", "nextChecks", "pendingJudgments"):
        for item in getattr(reading, part):
            check_prose(item.text)
            if item.numericFact:
                raise QualityError(UNVERIFIED_VALUE)
            if part != "pendingJudgments" and _asserts_cause(item.text, check=part == "nextChecks"):
                raise QualityError(f"reading.{part} 中的{CAUSAL_LIMIT}")
            refs = [by_id[ref] for ref in item.evidenceIds]
            if part == "summary" and all(row.nature == "rumor" or row.kind == "news" and row.source != "demo"
                                         and not row.filing and not (row.material and row.material.has_original_detail)
                                         for row in refs):
                raise QualityError("不能仅凭标题或传闻发布结论，请补充正文或原始观测。")
    if not automatic:
        return
    summary = {ref for claim in reading.summary for ref in claim.evidenceIds}
    check_directions(reading.headline, [by_id[ref] for ref in summary])
    for claim in [*reading.summary, *reading.risks]:
        check_directions(claim.text, [by_id[ref] for ref in claim.evidenceIds])
    if not reading.risks or not reading.nextChecks:
        raise QualityError("补充有引用的反例或局限，以及可证伪的下一项核查条件。")
    texts = [_wording(item.text)
             for item in [*reading.summary, *reading.risks, *reading.nextChecks, *reading.pendingJudgments]]
    if not all(texts) or len(texts) != len(set(texts)):
        raise QualityError("不同栏目请提供独立信息，结论、反例和下一步不得重复。")


_CONDITION = re.compile(
    r"(?:上次|上期|前次|此前|原)(?:登记|提出|设定|记录|的|收盘|价格|走势|核查|验证|方向){0,6}条件"
    r"(未能满足|没有满足|未满足|不满足|未达成|未兑现|不成立|已满足|满足|达成|兑现|成立)"
)


def check_condition_text(reading: Reading, check: AgentComparison | None) -> None:
    """A missed or still open condition cannot be claimed as fulfilled in prose."""
    if not check:
        return
    for text in [reading.headline, *(claim.text for claim in [*reading.summary, *reading.risks])]:
        for clause in re.split(r"[，,。！？；;]", re.sub(r"\s+", "", text)):
            if _UNCERTAIN.search(clause):
                continue
            for outcome in _CONDITION.findall(clause):
                expected = "missed" if outcome.startswith(("未", "不", "没有")) else "met"
                if check.result != expected:
                    raise QualityError("对上次条件的表述与程序核查结果不一致。修订、待核查或不可比不能判为满足或未满足。")


_MOVES = r"上涨|上升|走高|上行|下降|下跌|走低|下行|持平"
_MOVEMENT_END = r"(?!幅度|预期|风险|潜力|可能|压力|空间)"
_QUOTE_MOVE = re.compile(
    r"(盘口中点|盘口报价|隐含概率|合约价格|标记价格|资金费率|未平仓量)"
    r"(?:较此前|较前次快照|明显|小幅|大幅|有所|本次|出现){0,2}" + rf"({_MOVES})" + _MOVEMENT_END
)
_REVISION_MOVE = re.compile(
    r"(同一统计期修订|前值修订|前值|上期读数|同版相邻观测变化|同版相邻观测|跨报告净变化|跨报告变化)"
    r"(?:已|被|有所|小幅|大幅|本次|显示|后){0,3}(上调|下调|上修|下修|为正|为负|为零|" + _MOVES + ")" + _MOVEMENT_END
)
_RELEASE_CLAIM = re.compile(
    r"(?:首发值|首次发布值|初值)(?:已|为|是|高于|低于|上升|下降)"
    r"|(?:旧版|上期|前次)(?:数据|读数|数值)?(?:就是|是|等于|代表)(?:首发|首次发布|初值)"
    r"|(?:超出|高于|低于|不及|符合|好于|差于)(?:市场|一致|经济学家)?预期"
)
_SETTLEMENT_CLAIM = re.compile(
    r"(?:已经?|确认|确定|必然|必定|肯定)(?:会|将)?(?:发生|结算|兑现|胜出|获胜|兑付)"
    r"|(?:真实|实际|客观)(?:发生)?概率(?:已|有所|明显|就是|等于|为|确实)?(?:上升|提高|下降|走高|走低|盘口|报价|中点)"
    r"|(?:中点|报价|价格)(?:就)?(?:是|等于|代表|反映了)(?:真实|实际|客观)(?:发生)?概率"
)


def _move_sign(word: str) -> int:
    if word in ("持平", "为零"):
        return 0
    return 1 if word in ("上涨", "上升", "走高", "上行", "为正") else -1


def _check_return(clause: str, returns: list[EvidenceItem]) -> None:
    # Match the actual ticker and an unambiguous horizon. An endpoint
    # return cannot refute a claim about a different day or another asset.
    if re.search(r"(?:当日|今日|昨日|单日|盘中|前期|前日|次日|曾经|一度)", clause):
        return
    period = re.search(r"(\d+)[期日]", clause)
    signs = {}
    for item in returns:
        symbol, _, title = item.title.partition(" · ")
        if not symbol or period and not re.search(rf"(?<!\d){period[1]}\s*期", title):
            continue
        signs.setdefault(symbol, set()).add((item.value > 0) - (item.value < 0))
    generic = r"|标的|该股|股价|收盘价" if len(signs) == 1 else ""
    for symbol, directions in signs.items():
        if len(directions) != 1:
            continue
        pattern = (
            rf"(?<![A-Z0-9.\-])(?:{re.escape(symbol)}{generic})"
            r"(?:区间内?|同期|累计|价格|股价|表现|收盘价?|收益率?|本期|小幅|大幅|整体|仍|连续|近|\d+[期日]){0,6}"
            rf"(未|没有)?({_MOVES}|为正|为负|为零)" + _MOVEMENT_END
        )
        for negation, word in re.findall(pattern, clause, re.I):
            if (_move_sign(word) in directions) == bool(negation):
                raise QualityError("标的涨跌与所引区间收益方向不符。请分别核对自身收益和相对表现。")


def _check_spread(clause: str, spreads: dict, inherited: int | None = None) -> None:
    periods = {str(value) for value in periods_in(clause)}
    if not periods and session_date_in(clause):
        periods = {"1"}
    elif not periods and inherited is not None:
        periods = {str(inherited)}
    pairs = {}
    for (subject, peer, horizon), signs in spreads.items():
        if len(periods) == 1 and horizon and horizon not in periods:
            continue
        pairs.setdefault((subject, peer), set()).update(signs)
    modifiers = r"(?:同期|区间|明显|小幅|大幅|仍|表现|整体|累计|近|\d+[期日]|内){0,4}"
    diagnostic = "相对表现与所引收益差方向不符。请按 computedReadings 分开核对标的收益和相对收益差。"
    for (subject, peer), signs in pairs.items():
        if len(signs) != 1:
            continue
        if len(pairs) == 1 and any(_move_sign(word) not in signs for word in
                                   re.findall(r"收益差(为正|为负|为零)", clause)):
            raise QualityError(diagnostic)
        other = re.escape(peer) + (r"|同期基准|基准|对照" if len(pairs) == 1 else "")
        own = re.escape(subject)
        for left, right, factor in ((own + "|标的|该股", other, 1), (other, own, -1)):
            pattern = (rf"(?<![A-Z0-9])(?:{left}){modifiers}(跑赢|跑输)(?:了)?(?:{right})(?![A-Z0-9])")
            for word in re.findall(pattern, clause, re.I):
                if factor * (1 if word == "跑赢" else -1) not in signs:
                    raise QualityError(diagnostic)


_CHECK_AFTER = re.compile(
    r"(?:下(?:一个|一)?(?:交易日|期|日线|完整日|收盘)|次日)"
    r"|(?<![.\d零一二两三四五六七八九十])(?:再过|第)?(?:\d{1,3}|[一二两三四五六七八九十])(?:个)?(?:交易日|期)(?:收盘)?后"
)
_SHALLOWER = re.compile(
    r"(?<!期末)回撤(?:(?!期末|波动率|不能|无法|不可能|不会|没有|[。；;]).){0,24}(?:变浅|收窄|减轻|减小|变小)"
)


def drawdown_conflicts(reading: Reading, evidence: dict[str, EvidenceItem]) -> Iterator[tuple[int, str, int, int | None]]:
    """Use only the retained prices to bound a proposed rolling-window follow-up."""
    for index, claim in enumerate(reading.nextChecks, 1):
        text = re.sub(r"\s+", "", normalize("NFKC", claim.text))
        when = _CHECK_AFTER.search(text)
        if (not when or "最大回撤" not in text or not _SHALLOWER.search(text)
                or re.search(r"不可能|不能|无法|前一等长|相邻窗口|非重叠|移出|滚出", text)):
            continue
        steps = 1 if when[0].startswith(("下", "次")) else next(iter(periods_in(when[0])), None)
        if not steps:
            continue
        for ref in claim.evidenceIds:
            if not (bound := drawdown_bounds(evidence[ref], evidence)):
                continue
            earliest = bound.earliest_shallower
            if earliest is not None and earliest <= steps:
                continue
            yield index, ref, steps, earliest


def drawdown_issue(reading: Reading, evidence: dict[str, EvidenceItem]) -> str | None:
    conflict = next(drawdown_conflicts(reading, evidence), None)
    if not conflict:
        return None
    index, ref, steps, earliest = conflict
    location = f"下一步核查第 {index} 条（E{list(evidence).index(ref) + 1}）"
    if earliest is None:
        return location + "的最大回撤已为零，不能变浅。可核对是否出现新的回撤。"
    target = "下一期" if steps == 1 else f"再过 {steps} 期"
    return (f"{location}的滚动窗口仍保留原峰谷，{target}最大回撤不能变浅。"
            f"从该记录起最早再过 {earliest} 期才可能变浅。可另行核对期末回撤。")


def risk_issue(reading: Reading, evidence: dict[str, EvidenceItem]) -> str | None:
    """Check whether a follow-up is feasible and whether each risk comparison stands on its own."""
    if issue := drawdown_issue(reading, evidence):
        return issue
    for claim in [*reading.summary, *reading.risks]:
        text = re.sub(r"\s+", "", normalize("NFKC", claim.text))
        if "波动率" not in text or "回撤" not in text:
            continue
        cited = [evidence[ref] for ref in claim.evidenceIds]
        for clause in re.split(r"[,。！？;]", text):
            if _UNCERTAIN.search(clause):
                continue
            for label, negation, change in _RISK_COMPARISON.findall(clause):
                measure = "最大回撤" if label == "回撤" else label
                try:
                    check_directions(measure + negation + change, cited)
                except QualityError as error:
                    return "比较回撤与波动率时，在同一条内分别引用两项变化量。" + str(error)
    return None


def check_directions(text: str, cited: list[EvidenceItem]) -> None:
    """Veto clear reversals. Silence on other language does not certify a claim."""
    filings, spreads = {}, {}
    volumes, returns = [], []
    quote_moves = {}
    revisions = {}
    macro_directions = set()
    has_macro = any(item.kind == "macro" for item in cited)
    drawdowns = {"最大回撤": set(), "期末回撤": set()}
    has_book = any(item.kind == "probability" for item in cited)
    changes = {"波动率": set(), "最大回撤": set()}
    for item in cited:
        if not item.calculation or item.value is None:
            continue
        formula = item.calculation.formula
        if formula == RETURN_FORMULA:
            returns.append(item)
        elif formula in (*REVISION_LABELS, MACRO_FORMULA):
            has_macro = True
            direction = (item.value > 0) - (item.value < 0)
            if formula == MACRO_FORMULA:
                macro_directions.add(direction)
            else:
                revisions[formula] = direction
        elif formula in (BOOK_FORMULA, FUTURES_FORMULA):
            has_book = has_book or formula == BOOK_FORMULA
            labels = (("盘口中点", "盘口报价", "隐含概率", "合约价格") if formula == BOOK_FORMULA
                      else [word for word in ("标记价格", "资金费率", "未平仓量") if word in item.title])
            for label in labels:
                quote_moves.setdefault(label, set()).add((item.value > 0) - (item.value < 0))
        elif formula in (DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA):
            drawdowns["最大回撤" if formula == DRAWDOWN_FORMULA else "期末回撤"].add(item.value < 0)
        elif formula == SPREAD_FORMULA:
            subject, _, peer = item.title.partition(" · ")[0].partition(" 相对 ")
            if subject and peer:
                period = re.search(r"(\d+)\s*期收益差", item.title)
                horizon = period[1] if period else None
                spreads.setdefault((subject, peer, horizon), set()).add((item.value > 0) - (item.value < 0))
        elif formula == FILING_FORMULA:
            field = item.title.partition(" · ")[0].replace(" ", "")
            filings.setdefault(field, set()).add((item.value > 0) - (item.value < 0))
        elif formula == VOLUME_FORMULA:
            volumes.append(item.value)
        elif formula in (VOLATILITY_CHANGE, DRAWDOWN_CHANGE):
            label = "波动率" if formula == VOLATILITY_CHANGE else "最大回撤"
            # Increasing depth corresponds to a more negative drawdown.
            measured = item.value if formula == VOLATILITY_CHANGE else -item.value
            changes[label].add((measured > 0) - (measured < 0))
    text = re.sub(r"\s+", "", normalize("NFKC", text))
    last_period = None
    for clause in re.split(r"[，,]|([。！？；;])", text):
        if clause and clause in "。！？；;":
            last_period = None
            continue
        if not clause or _UNCERTAIN.search(clause):
            continue
        if has_macro and _RELEASE_CLAIM.search(clause):
            raise QualityError("仅凭归档版本无法确认首次发布值或市场预期差，请只说明已核对的观测变化。")
        if revisions:
            for label, word in _REVISION_MOVE.findall(clause):
                key = WITHIN if label.startswith("同版") else ACROSS if label.startswith("跨报告") else REVISION
                sign = 1 if word in ("上调", "上修") else _move_sign(word)
                if revisions.get(key) != sign:
                    raise QualityError("请分别核对前值修订、同版相邻观测和跨报告净变化的方向与引用。")
        if has_book and _SETTLEMENT_CLAIM.search(clause):
            raise QualityError("盘口中点不等于实际发生概率或结算结果。请只说明已核对的报价。")
        for label, word in _QUOTE_MOVE.findall(clause):
            if len(quote_moves.get(label, ())) == 1 and _move_sign(word) not in quote_moves[label]:
                raise QualityError("快照变化方向与所引差额不符。请依据同一合约的两次读数判断。")
        if returns:
            _check_return(clause, returns)
        for label, word in re.findall(r"(最大回撤|期末回撤)(?:幅度)?为(负|正|零)", clause):
            values = drawdowns[label]
            if values and (word == "正" or (word == "负") not in values):
                raise QualityError("回撤按非正数表示。请核对所引窗口的回撤与变化量，二者含义不同。")
        for label, negation, word in _RISK_CHANGE.findall(clause):
            if not changes[label]:
                raise QualityError(
                    '跨期风险判断需调用 risk_window 并设置 comparison 为 "previous"，引用对应差额。否则只说本期风险。'
                )
            if "显著" in clause:
                raise QualityError("风险差额只能说明方向，不足以判断显著性。")
            growing = word in ("上升", "提高", "升高", "抬升", "增加", "扩大", "加深")
            expected = 0 if word == "持平" else 1 if growing else -1
            if len(changes[label]) == 1 and (expected in changes[label]) == bool(negation):
                note = ("回撤差额为正表示变浅，为负表示加深。" if label == "最大回撤"
                        else "波动率差额为正表示升高，为负表示降低。")
                raise QualityError(f"风险变化的方向与前一等长窗口不符。请核对{label}。{note}请按对应差额分开陈述。")
        _check_volume(clause, volumes)
        if returns and (move := _UNBROKEN_PRICE.search(clause)):
            positive = move[1] in ("上涨", "上升", "走高")
            if not any(
                row.calculation and row.calculation.formula == SPREAD_FORMULA and row.calculation.window
                and row.calculation.window.pairedReturns
                and all(sample.leftReturn > 0 if positive else sample.leftReturn < 0
                        for sample in row.calculation.window.pairedReturns)
                for row in cited
            ):
                raise QualityError("区间起止价格不能说明每天涨跌。请只概括区间方向，避免把区间变化写成持续单边走势。")
        if _MONEY_FLOW.search(clause) and all(
            item.kind in ("calculation", "price", "volume") for item in cited
        ):
            raise QualityError("成交量和价格无法确认资金流向或交易主体。请删除该推断。")
        for metric, verb in _FILING_CHANGE.findall(clause):
            directions = filings.get(_FILING_NAMES.get(metric, metric), set())
            if len(directions) == 1 and _FILING_DIRECTIONS[verb] not in directions:
                raise QualityError("财报变化方向与所引差额相反。请按 computedReadings 分开核对收入和利润。")
        for metric, neg, word, equal in _FILING_COMPARE.findall(clause):
            if _wrong_comparison(filings.get(_FILING_NAMES.get(metric, metric), set()), neg, word, equal):
                raise QualityError("财报变化方向与所引差额相反。请逐项核对原列和对照列。")
        for name, neg, word, equal in _QUOTE_COMPARE.findall(clause):
            if _wrong_comparison(quote_moves.get(name, set()), neg, word, equal):
                raise QualityError("快照变化方向与所引差额不符。请依据同一合约的两次读数判断。")
        for neg, word, equal in _MACRO_COMPARE.findall(clause):
            if _wrong_comparison(macro_directions, neg, word, equal):
                raise QualityError("宏观变化方向与所引同版序列不符。请核对期初与末次读数。")
        if spreads:
            _check_spread(clause, spreads, last_period)
            if periods := periods_in(clause):
                last_period = periods[-1]
            elif session_date_in(clause):
                last_period = 1
